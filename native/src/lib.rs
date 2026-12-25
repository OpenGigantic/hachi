//! Bind the turn decision without running its effects.
#![forbid(unsafe_code)]

#[pyo3::pymodule]
mod hachi_native {
    use hachi_turn_decision::{choose_model_response_action as choose, ModelResponseAction};
    use pyo3::prelude::*;
    use pyo3::types::PyString;

    /// Return the action for a normalized model response.
    #[pyfunction]
    #[pyo3(signature = (*, has_text, has_tool_calls, stop_reason))]
    fn choose_model_response_action(
        has_text: bool,
        has_tool_calls: bool,
        stop_reason: Option<&Bound<'_, PyString>>,
    ) -> &'static str {
        // Replacing a lone surrogate cannot turn an unknown reason into an ASCII stop reason.
        let reason = stop_reason.map(|value| value.to_string_lossy());
        match choose(has_text, has_tool_calls, reason.as_deref()) {
            ModelResponseAction::FinishEmpty => "finish_empty",
            ModelResponseAction::Finish => "finish",
            ModelResponseAction::FinishTruncated => "finish_truncated",
            ModelResponseAction::DispatchTools => "dispatch_tools",
        }
    }
}
