//! Bind pure-Rust turn decisions and ObjectGraph parsing without running effects.
#![forbid(unsafe_code)]

#[pyo3::pymodule]
mod hachi_native {
    use hachi_og_parser::{
        parse_og_str as parse_og_core, OGChangelogEntry, OGFile, OGFileMeta, OGIndexEntry, OGNode,
    };
    use hachi_turn_decision::{
        choose_model_response_action as choose, InterruptAction, IterationAction,
        ModelResponseAction, PostModelBudgetAction, PreModelBudgetAction, TurnBoundaryConfig,
        TurnBoundaryState as CoreTurnBoundaryState,
    };
    use pyo3::exceptions::PyValueError;
    use pyo3::prelude::*;
    use pyo3::types::{PyDict, PyList, PyString};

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

    /// Owned per-turn iteration and budget boundary state (no shared Rust state).
    #[pyclass(name = "TurnBoundaryState")]
    struct PyTurnBoundaryState {
        inner: CoreTurnBoundaryState,
    }

    #[pymethods]
    impl PyTurnBoundaryState {
        #[new]
        #[pyo3(signature = (
            *,
            max_iterations,
            max_tokens = 0,
            max_cost_usd = 0.0,
            token_safety_ceiling = 2_000_000,
            max_tokens_per_turn = 0,
            max_cost_per_turn = 0.0,
            turn_tokens_start = 0,
            turn_cost_start = 0.0,
            wall_deadline = None,
        ))]
        #[allow(clippy::too_many_arguments)]
        fn new(
            max_iterations: i64,
            max_tokens: i64,
            max_cost_usd: f64,
            token_safety_ceiling: i64,
            max_tokens_per_turn: i64,
            max_cost_per_turn: f64,
            turn_tokens_start: i64,
            turn_cost_start: f64,
            wall_deadline: Option<f64>,
        ) -> Self {
            Self {
                inner: CoreTurnBoundaryState::new(TurnBoundaryConfig {
                    max_iterations,
                    max_tokens,
                    max_cost_usd,
                    token_safety_ceiling,
                    max_tokens_per_turn,
                    max_cost_per_turn,
                    turn_tokens_start,
                    turn_cost_start,
                    wall_deadline,
                }),
            }
        }

        #[getter]
        fn iterations(&self) -> i64 {
            self.inner.iterations()
        }

        fn begin_iteration(&mut self) -> &'static str {
            match self.inner.begin_iteration() {
                IterationAction::Continue => "continue",
                IterationAction::StopIterationLimit => "stop_iteration_limit",
            }
        }

        #[pyo3(signature = (*, cancelled, now_monotonic))]
        fn check_interrupt(&self, cancelled: bool, now_monotonic: f64) -> &'static str {
            match self.inner.check_interrupt(cancelled, now_monotonic) {
                InterruptAction::Continue => "continue",
                InterruptAction::StopCancelled => "stop_cancelled",
                InterruptAction::StopTimeLimit => "stop_time_limit",
            }
        }

        #[pyo3(signature = (
            *,
            has_cost_tracker,
            total_tokens,
            cache_read_tokens,
            estimated_cost_usd,
            next_call_max_tokens,
        ))]
        fn check_pre_model_budget(
            &self,
            has_cost_tracker: bool,
            total_tokens: i64,
            cache_read_tokens: i64,
            estimated_cost_usd: f64,
            next_call_max_tokens: i64,
        ) -> &'static str {
            match self.inner.check_pre_model_budget(
                has_cost_tracker,
                total_tokens,
                cache_read_tokens,
                estimated_cost_usd,
                next_call_max_tokens,
            ) {
                PreModelBudgetAction::Continue => "continue",
                PreModelBudgetAction::StopSessionTokens => "stop_session_tokens",
                PreModelBudgetAction::StopSessionCost => "stop_session_cost",
                PreModelBudgetAction::StopSafetyCeiling => "stop_safety_ceiling",
            }
        }

        #[pyo3(signature = (*, has_cost_tracker, total_tokens, estimated_cost_usd))]
        fn check_post_model_budget(
            &self,
            has_cost_tracker: bool,
            total_tokens: i64,
            estimated_cost_usd: f64,
        ) -> &'static str {
            match self.inner.check_post_model_budget(
                has_cost_tracker,
                total_tokens,
                estimated_cost_usd,
            ) {
                PostModelBudgetAction::Continue => "continue",
                PostModelBudgetAction::StopTurnTokens => "stop_turn_tokens",
                PostModelBudgetAction::ConfirmTurnCost => "confirm_turn_cost",
            }
        }
    }

    /// Parse raw `.og` text into a plain Python dict matching `OGFile.model_dump()`.
    ///
    /// File I/O stays in Python; parser limit and `::api` violations raise `ValueError`.
    #[pyfunction]
    #[pyo3(signature = (raw_text, *, source_file = ""))]
    fn parse_og_str(py: Python<'_>, raw_text: &str, source_file: &str) -> PyResult<Py<PyDict>> {
        let parsed = parse_og_core(raw_text, source_file)
            .map_err(|err| PyValueError::new_err(err.message))?;
        og_file_to_dict(py, &parsed)
    }

    fn kv_to_dict<'py>(
        py: Python<'py>,
        entries: &[(String, String)],
    ) -> PyResult<Bound<'py, PyDict>> {
        let dict = PyDict::new(py);
        for (key, value) in entries {
            dict.set_item(key, value)?;
        }
        Ok(dict)
    }

    fn meta_to_dict<'py>(py: Python<'py>, meta: &OGFileMeta) -> PyResult<Bound<'py, PyDict>> {
        let dict = PyDict::new(py);
        dict.set_item("title", &meta.title)?;
        dict.set_item("version", &meta.version)?;
        dict.set_item("author", &meta.author)?;
        dict.set_item("created", &meta.created)?;
        dict.set_item("updated", &meta.updated)?;
        dict.set_item("domain", &meta.domain)?;
        dict.set_item("scope", &meta.scope)?;
        dict.set_item("tools", &meta.tools)?;
        dict.set_item("min_agent_version", &meta.min_agent_version)?;
        dict.set_item("checksum", &meta.checksum)?;
        Ok(dict)
    }

    fn index_entry_to_dict<'py>(
        py: Python<'py>,
        entry: &OGIndexEntry,
    ) -> PyResult<Bound<'py, PyDict>> {
        let dict = PyDict::new(py);
        dict.set_item("node_id", &entry.node_id)?;
        dict.set_item("node_type", &entry.node_type)?;
        dict.set_item("scope", &entry.scope)?;
        dict.set_item("confidence", entry.confidence)?;
        dict.set_item("keywords", PyList::new(py, &entry.keywords)?)?;
        Ok(dict)
    }

    fn changelog_entry_to_dict<'py>(
        py: Python<'py>,
        entry: &OGChangelogEntry,
    ) -> PyResult<Bound<'py, PyDict>> {
        let dict = PyDict::new(py);
        dict.set_item("date", &entry.date)?;
        dict.set_item("action", &entry.action)?;
        dict.set_item("target", &entry.target)?;
        dict.set_item("description", &entry.description)?;
        Ok(dict)
    }

    fn node_to_dict<'py>(py: Python<'py>, node: &OGNode) -> PyResult<Bound<'py, PyDict>> {
        let dict = PyDict::new(py);
        dict.set_item("name", &node.name)?;
        dict.set_item("source_file", &node.source_file)?;
        dict.set_item("role", &node.role)?;
        dict.set_item("scope", &node.scope)?;
        dict.set_item("keywords", PyList::new(py, &node.keywords)?)?;
        dict.set_item("requires", PyList::new(py, &node.requires)?)?;
        dict.set_item("requires_auth", PyList::new(py, &node.requires_auth)?)?;
        dict.set_item("dense", &node.dense)?;
        dict.set_item("full", &node.full)?;
        dict.set_item("summary", &node.summary)?;
        dict.set_item("code_blocks", kv_to_dict(py, &node.code_blocks)?)?;
        dict.set_item("steps", PyList::new(py, &node.steps)?)?;
        dict.set_item("list_items", PyList::new(py, &node.list_items)?)?;
        dict.set_item("table", &node.table)?;
        dict.set_item("warning", &node.warning)?;
        dict.set_item("note", &node.note)?;
        dict.set_item("example", &node.example)?;
        dict.set_item("reference", kv_to_dict(py, &node.reference)?)?;
        dict.set_item("assertions", PyList::new(py, &node.assertions)?)?;
        dict.set_item("edges", PyList::new(py, &node.edges)?)?;
        dict.set_item("traverse", kv_to_dict(py, &node.traverse)?)?;
        dict.set_item("config", kv_to_dict(py, &node.config)?)?;
        dict.set_item("tool_def", kv_to_dict(py, &node.tool_def)?)?;

        let api_defs = PyDict::new(py);
        for (name, kv) in &node.api_defs {
            api_defs.set_item(name, kv_to_dict(py, kv)?)?;
        }
        dict.set_item("api_defs", api_defs)?;
        Ok(dict)
    }

    fn og_file_to_dict(py: Python<'_>, file: &OGFile) -> PyResult<Py<PyDict>> {
        let dict = PyDict::new(py);
        dict.set_item("source_file", &file.source_file)?;
        dict.set_item("meta", meta_to_dict(py, &file.meta)?)?;

        let index_list = PyList::empty(py);
        for entry in &file.index {
            index_list.append(index_entry_to_dict(py, entry)?)?;
        }
        dict.set_item("index", index_list)?;

        dict.set_item("og_schema", kv_to_dict(py, &file.og_schema)?)?;

        let changelog_list = PyList::empty(py);
        for entry in &file.changelog {
            changelog_list.append(changelog_entry_to_dict(py, entry)?)?;
        }
        dict.set_item("changelog", changelog_list)?;

        let nodes_list = PyList::empty(py);
        for node in &file.nodes {
            nodes_list.append(node_to_dict(py, node)?)?;
        }
        dict.set_item("nodes", nodes_list)?;
        Ok(dict.unbind())
    }
}
