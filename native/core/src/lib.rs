//! Turn-kernel decisions separate from executing their host effects.
#![forbid(unsafe_code)]

mod boundaries;

pub use boundaries::{
    InterruptAction, IterationAction, PostModelBudgetAction, PreModelBudgetAction,
    TurnBoundaryConfig, TurnBoundaryState,
};

/// A decision for the host, not permission to execute a tool.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ModelResponseAction {
    FinishEmpty,
    Finish,
    FinishTruncated,
    DispatchTools,
}

/// Choose the next action without running tools or changing conversation state.
pub fn choose_model_response_action(
    has_text: bool,
    has_tool_calls: bool,
    stop_reason: Option<&str>,
) -> ModelResponseAction {
    use ModelResponseAction::*;

    if has_tool_calls {
        DispatchTools
    } else if !has_text {
        FinishEmpty
    } else if matches!(stop_reason, Some("max_tokens" | "length")) {
        FinishTruncated
    } else {
        Finish
    }
}

#[cfg(test)]
mod tests {
    use super::{choose_model_response_action as choose, ModelResponseAction::*};

    #[test]
    fn a_tool_request_takes_precedence_over_the_output_limit() {
        for reason in ["max_tokens", "length"] {
            for has_text in [false, true] {
                assert_eq!(choose(has_text, true, Some(reason)), DispatchTools);
            }
        }
    }

    #[test]
    fn an_empty_reply_finishes_without_a_truncation_marker() {
        assert_eq!(choose(false, false, Some("max_tokens")), FinishEmpty);
    }

    #[test]
    fn both_known_output_limit_reasons_mark_a_text_reply_as_truncated() {
        for reason in ["max_tokens", "length"] {
            assert_eq!(choose(true, false, Some(reason)), FinishTruncated);
        }
    }

    #[test]
    fn a_text_reply_without_a_known_output_limit_finishes() {
        for reason in [None, Some("stop"), Some("LENGTH")] {
            assert_eq!(choose(true, false, reason), Finish);
        }
    }
}
