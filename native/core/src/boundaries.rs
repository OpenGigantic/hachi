//! Owned per-turn iteration and budget boundary decisions.
//!
//! Each turn creates its own `TurnBoundaryState` value; no state is shared across
//! turns or sessions. Policy approvals (such as spend confirmation prompts) stay
//! in the Python host: `ConfirmTurnCost` is a request for host confirmation, not
//! permission to proceed.

/// Decision taken at the top of each loop iteration before calling the model.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum IterationAction {
    Continue,
    StopIterationLimit,
}

/// Cooperative cancellation and wall-clock deadline decision.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum InterruptAction {
    Continue,
    StopCancelled,
    StopTimeLimit,
}

/// Pre-model budget decision taken before generating the next model response.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum PreModelBudgetAction {
    Continue,
    StopSessionTokens,
    StopSessionCost,
    StopSafetyCeiling,
}

/// Post-model per-turn budget decision taken after recording model usage.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum PostModelBudgetAction {
    Continue,
    StopTurnTokens,
    ConfirmTurnCost,
}

/// Immutable limits and baseline snapshot captured at the start of one turn.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct TurnBoundaryConfig {
    pub max_iterations: i64,
    pub max_tokens: i64,
    pub max_cost_usd: f64,
    pub token_safety_ceiling: i64,
    pub max_tokens_per_turn: i64,
    pub max_cost_per_turn: f64,
    pub turn_tokens_start: i64,
    pub turn_cost_start: f64,
    pub wall_deadline: Option<f64>,
}

/// Owned per-turn boundary state tracking iteration progress and budget limits.
#[derive(Debug, Clone, PartialEq)]
pub struct TurnBoundaryState {
    config: TurnBoundaryConfig,
    iterations: i64,
}

impl TurnBoundaryState {
    /// Start a new turn with zero completed iterations and frozen turn limits.
    pub fn new(config: TurnBoundaryConfig) -> Self {
        Self {
            config,
            iterations: 0,
        }
    }

    /// Return the current 1-based iteration count (0 before the first iteration).
    pub fn iterations(&self) -> i64 {
        self.iterations
    }

    /// Advance into the next iteration if below `max_iterations`, else stop.
    pub fn begin_iteration(&mut self) -> IterationAction {
        if self.iterations < self.config.max_iterations {
            self.iterations += 1;
            IterationAction::Continue
        } else {
            IterationAction::StopIterationLimit
        }
    }

    /// Evaluate cooperative cancellation and the turn's wall-clock deadline.
    ///
    /// Cancellation takes precedence over the wall-clock deadline, matching
    /// `ExecutionLoop.run` and `ExecutionLoop._stream_generate`. The Python host
    /// supplies monotonic clock readings so Rust never reads an OS clock directly.
    pub fn check_interrupt(&self, cancelled: bool, now_monotonic: f64) -> InterruptAction {
        if cancelled {
            return InterruptAction::StopCancelled;
        }
        if let Some(deadline) = self.config.wall_deadline {
            if now_monotonic >= deadline {
                return InterruptAction::StopTimeLimit;
            }
        }
        InterruptAction::Continue
    }

    /// Evaluate session budgets and the pre-flight token safety ceiling (BB-116).
    ///
    /// Order matches `ExecutionLoop.run`: session token cap, session cost cap,
    /// then the always-on safety ceiling excluding cache-read tokens.
    pub fn check_pre_model_budget(
        &self,
        has_cost_tracker: bool,
        total_tokens: i64,
        cache_read_tokens: i64,
        estimated_cost_usd: f64,
        next_call_max_tokens: i64,
    ) -> PreModelBudgetAction {
        if !has_cost_tracker {
            return PreModelBudgetAction::Continue;
        }
        if self.config.max_tokens > 0 && total_tokens >= self.config.max_tokens {
            return PreModelBudgetAction::StopSessionTokens;
        }
        if self.config.max_cost_usd > 0.0 && estimated_cost_usd >= self.config.max_cost_usd {
            return PreModelBudgetAction::StopSessionCost;
        }
        // BB-116: cache reads re-read the same prefix; count only fresh tokens
        // plus the bounded worst-case output tokens for the upcoming call.
        let consumed = total_tokens.saturating_sub(cache_read_tokens);
        let projected = consumed.saturating_add(next_call_max_tokens);
        if projected >= self.config.token_safety_ceiling {
            return PreModelBudgetAction::StopSafetyCeiling;
        }
        PreModelBudgetAction::Continue
    }

    /// Evaluate per-turn token and cost deltas against the baseline from turn start.
    ///
    /// A per-turn cost breach returns `ConfirmTurnCost` so the Python host can run
    /// its `AskBeforeGuard` approval check rather than letting Rust decide policy.
    pub fn check_post_model_budget(
        &self,
        has_cost_tracker: bool,
        total_tokens: i64,
        estimated_cost_usd: f64,
    ) -> PostModelBudgetAction {
        if !has_cost_tracker
            || (self.config.max_cost_per_turn <= 0.0 && self.config.max_tokens_per_turn <= 0)
        {
            return PostModelBudgetAction::Continue;
        }
        let turn_tokens = total_tokens.saturating_sub(self.config.turn_tokens_start);
        let turn_cost = estimated_cost_usd - self.config.turn_cost_start;
        if self.config.max_tokens_per_turn > 0 && turn_tokens >= self.config.max_tokens_per_turn {
            return PostModelBudgetAction::StopTurnTokens;
        }
        if self.config.max_cost_per_turn > 0.0 && turn_cost >= self.config.max_cost_per_turn {
            return PostModelBudgetAction::ConfirmTurnCost;
        }
        PostModelBudgetAction::Continue
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn base_config() -> TurnBoundaryConfig {
        TurnBoundaryConfig {
            max_iterations: 2,
            max_tokens: 1_000,
            max_cost_usd: 1.0,
            token_safety_ceiling: 2_000_000,
            max_tokens_per_turn: 500,
            max_cost_per_turn: 0.25,
            turn_tokens_start: 100,
            turn_cost_start: 0.125,
            wall_deadline: Some(100.0),
        }
    }

    #[test]
    fn iteration_limit_stops_after_max_iterations() {
        let mut state = TurnBoundaryState::new(base_config());
        assert_eq!(state.iterations(), 0);
        assert_eq!(state.begin_iteration(), IterationAction::Continue);
        assert_eq!(state.iterations(), 1);
        assert_eq!(state.begin_iteration(), IterationAction::Continue);
        assert_eq!(state.iterations(), 2);
        assert_eq!(state.begin_iteration(), IterationAction::StopIterationLimit);
        assert_eq!(state.iterations(), 2);
    }

    #[test]
    fn non_positive_max_iterations_stops_immediately() {
        let mut cfg = base_config();
        cfg.max_iterations = 0;
        let mut state = TurnBoundaryState::new(cfg);
        assert_eq!(state.begin_iteration(), IterationAction::StopIterationLimit);
        assert_eq!(state.iterations(), 0);
    }

    #[test]
    fn pre_model_budget_checks_tokens_then_cost_then_safety_ceiling() {
        let mut cfg = base_config();
        cfg.token_safety_ceiling = 500;
        let state = TurnBoundaryState::new(cfg);

        // No cost tracker disables all pre-model budget checks.
        assert_eq!(
            state.check_pre_model_budget(false, 999_999, 0, 999.0, 999_999),
            PreModelBudgetAction::Continue
        );
        // Token cap precedes cost cap and safety ceiling.
        assert_eq!(
            state.check_pre_model_budget(true, 1_000, 0, 5.0, 0),
            PreModelBudgetAction::StopSessionTokens
        );
        // Cost cap precedes safety ceiling.
        assert_eq!(
            state.check_pre_model_budget(true, 999, 0, 1.0, 0),
            PreModelBudgetAction::StopSessionCost
        );
        // BB-116: cache reads are excluded from the safety ceiling.
        assert_eq!(
            state.check_pre_model_budget(true, 900, 600, 0.2, 100),
            PreModelBudgetAction::Continue
        );
        // Projected fresh tokens + next_call_max_tokens hits safety ceiling.
        assert_eq!(
            state.check_pre_model_budget(true, 900, 600, 0.2, 200),
            PreModelBudgetAction::StopSafetyCeiling
        );
    }

    #[test]
    fn post_model_budget_checks_turn_deltas() {
        let state = TurnBoundaryState::new(base_config());
        assert_eq!(
            state.check_post_model_budget(false, 10_000, 10.0),
            PostModelBudgetAction::Continue
        );
        // Delta = 499 tokens, $0.24 -> under both limits.
        assert_eq!(
            state.check_post_model_budget(true, 599, 0.365),
            PostModelBudgetAction::Continue
        );
        // Token delta = 500 >= 500 precedes cost delta.
        assert_eq!(
            state.check_post_model_budget(true, 600, 1.00),
            PostModelBudgetAction::StopTurnTokens
        );
        // Cost delta = 0.375 - 0.125 == 0.25 >= 0.25 requests host confirmation.
        assert_eq!(
            state.check_post_model_budget(true, 599, 0.375),
            PostModelBudgetAction::ConfirmTurnCost
        );
    }

    #[test]
    fn interrupt_checks_cancellation_before_wall_deadline() {
        let state = TurnBoundaryState::new(base_config());
        // Before deadline and not cancelled -> continue.
        assert_eq!(
            state.check_interrupt(false, 99.9),
            InterruptAction::Continue
        );
        // Exact deadline match stops with time limit.
        assert_eq!(
            state.check_interrupt(false, 100.0),
            InterruptAction::StopTimeLimit
        );
        // Past deadline stops with time limit.
        assert_eq!(
            state.check_interrupt(false, 125.0),
            InterruptAction::StopTimeLimit
        );
        // Cancellation takes precedence even when also past the deadline or NaN.
        assert_eq!(
            state.check_interrupt(true, 125.0),
            InterruptAction::StopCancelled
        );
        assert_eq!(
            state.check_interrupt(true, f64::NAN),
            InterruptAction::StopCancelled
        );
        // NaN timestamp does not falsely fire the deadline (matches Python IEEE-754 >=).
        assert_eq!(
            state.check_interrupt(false, f64::NAN),
            InterruptAction::Continue
        );
    }

    #[test]
    fn interrupt_with_no_wall_deadline_only_honors_cancellation() {
        let mut cfg = base_config();
        cfg.wall_deadline = None;
        let state = TurnBoundaryState::new(cfg);
        assert_eq!(
            state.check_interrupt(false, 1_000_000.0),
            InterruptAction::Continue
        );
        assert_eq!(
            state.check_interrupt(true, 0.0),
            InterruptAction::StopCancelled
        );
    }
}
