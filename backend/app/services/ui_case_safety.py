"""Shared checks for UI steps that must not run with login credentials."""

import json


def has_screenshot(ui_steps: str | list | None) -> bool:
    if isinstance(ui_steps, str):
        try:
            ui_steps = json.loads(ui_steps)
        except ValueError:
            return False
    return isinstance(ui_steps, list) and any(
        isinstance(step, dict) and step.get("action") == "screenshot"
        for step in ui_steps
    )


def has_login_placeholder(ui_steps: list[dict]) -> bool:
    if isinstance(ui_steps, str):
        try:
            ui_steps = json.loads(ui_steps)
        except ValueError:
            return False
    if not isinstance(ui_steps, list):
        return False
    return any(
        "${AI_LOGIN_USERNAME}" in str(step.get("value") or "")
        or "${AI_LOGIN_PASSWORD}" in str(step.get("value") or "")
        for step in ui_steps
    )


def has_executable_assertion(case_type: str, payload: dict) -> bool:
    if case_type == "api":
        try:
            assertions = json.loads(payload.get("assertions") or "[]") if isinstance(payload.get("assertions"), str) else payload.get("assertions") or []
        except (TypeError, ValueError):
            return False
        return isinstance(assertions, list) and any(
            isinstance(item, dict)
            and item.get("type") in {"contains", "jsonpath", "gt", "lt", "regex", "rt_lt"}
            and (item.get("type") in {"contains", "regex", "rt_lt"} or bool(item.get("expr")))
            and item.get("expected") is not None
            and (item.get("type") not in {"contains", "regex", "rt_lt"} or bool(str(item.get("expected")).strip()))
            for item in assertions
        )
    if case_type == "ui":
        steps = payload.get("ui_steps") or []
        if isinstance(steps, str):
            try:
                steps = json.loads(steps)
            except (TypeError, ValueError):
                return False
        value_actions = {"expect_text", "expect_text_contains", "expect_value", "expect_url", "expect_title"}
        return isinstance(steps, list) and any(
            isinstance(step, dict)
            and step.get("action") in {
                "expect_visible", "expect_hidden", "expect_text", "expect_text_contains",
                "expect_value", "expect_enabled", "expect_disabled", "expect_checked",
                "expect_url", "expect_title",
            }
            and (step.get("action") not in value_actions or bool(str(step.get("value") or "").strip()))
            for step in steps
        )
    return False
