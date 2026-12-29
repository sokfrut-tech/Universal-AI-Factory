"""Pinned OpenAI BrowserToolset adapter-boundary tests.

These tests execute openai==3.74.1 against an in-memory fake driver only.
They do not launch a browser, make an API request, or access the network.
"""
from __future__ import annotations

import json
import unittest
from importlib.metadata import version
from typing import Callable

from openai.lib.browser import (
    AsyncBrowserToolset,
    BrowserCancelledError,
    BrowserConfirmContext,
    BrowserState,
    BrowserToolset,
    ClickInput,
)
from openai.types.responses import ResponseFunctionToolCall


def make_click_call() -> ResponseFunctionToolCall:
    return ResponseFunctionToolCall(
        type="function_call",
        name="browser_click",
        call_id="adapter-boundary-click",
        status="completed",
        arguments=json.dumps({"tab_id": "fixture-tab", "target": "submit-button"}),
    )


def initial_state() -> BrowserState:
    return {
        "tabs": [
            {
                "id": "fixture-tab",
                "title": "Synthetic local fixture",
                "url": "https://fixture.invalid/",
                "active": True,
            }
        ]
    }


class SyncMutatingDriver:
    def __init__(self) -> None:
        self.cancelled = False
        self.effects: list[str] = []
        self.click_calls = 0
        self.state_calls = 0
        self.received_cancelled: Callable[[], bool] | None = None

    def state(self) -> BrowserState:
        self.state_calls += 1
        return initial_state()

    def click(
        self,
        action: ClickInput,
        *,
        cancelled: Callable[[], bool] | None = None,
    ) -> None:
        self.click_calls += 1
        self.received_cancelled = cancelled
        # Simulate the external effect becoming durable before the SDK checks
        # cancellation after the handler returns.
        self.effects.append(action["target"])
        self.cancelled = True


class AsyncMutatingDriver:
    def __init__(self) -> None:
        self.cancelled = False
        self.effects: list[str] = []
        self.click_calls = 0
        self.state_calls = 0
        self.received_cancelled: Callable[[], bool] | None = None

    async def state(self) -> BrowserState:
        self.state_calls += 1
        return initial_state()

    async def click(
        self,
        action: ClickInput,
        *,
        cancelled: Callable[[], bool] | None = None,
    ) -> None:
        self.click_calls += 1
        self.received_cancelled = cancelled
        self.effects.append(action["target"])
        self.cancelled = True


def approve_action(_context: BrowserConfirmContext) -> bool:
    return True


async def approve_async_action(_context: BrowserConfirmContext) -> bool:
    return True


class PinnedBrowserToolsetAdapterTests(unittest.IsolatedAsyncioTestCase):
    def test_exact_sdk_version(self) -> None:
        self.assertEqual(version("openai"), "3.74.1")

    def test_sync_mutation_can_precede_browser_cancelled_error(self) -> None:
        driver = SyncMutatingDriver()
        events: list[dict[str, object]] = []
        toolset = BrowserToolset(
            driver, members=["click"], confirm=approve_action
        )

        with self.assertRaises(BrowserCancelledError):
            toolset.execute(
                make_click_call(),
                cancelled=lambda: driver.cancelled,
                on_diagnostic=events.append,
            )

        self.assertEqual(driver.effects, ["submit-button"])
        self.assertEqual(driver.click_calls, 1)
        self.assertIsNotNone(driver.received_cancelled)
        self.assertEqual(driver.state_calls, 1)
        self.assertEqual(events[-1]["stage"], "action")
        self.assertEqual(events[-1]["reason"], "cancelled")
        self.assertFalse(any(event["stage"] == "action" and event["reason"] == "completed" for event in events))

    async def test_async_mutation_can_precede_browser_cancelled_error(self) -> None:
        driver = AsyncMutatingDriver()
        events: list[dict[str, object]] = []
        toolset = AsyncBrowserToolset(
            driver, members=["click"], confirm=approve_async_action
        )

        with self.assertRaises(BrowserCancelledError):
            await toolset.execute(
                make_click_call(),
                cancelled=lambda: driver.cancelled,
                on_diagnostic=events.append,
            )

        self.assertEqual(driver.effects, ["submit-button"])
        self.assertEqual(driver.click_calls, 1)
        self.assertIsNotNone(driver.received_cancelled)
        self.assertEqual(driver.state_calls, 1)
        self.assertEqual(events[-1]["stage"], "action")
        self.assertEqual(events[-1]["reason"], "cancelled")
        self.assertFalse(any(event["stage"] == "action" and event["reason"] == "completed" for event in events))

    def test_sync_pre_dispatch_cancellation_does_not_invoke_driver(self) -> None:
        driver = SyncMutatingDriver()
        toolset = BrowserToolset(
            driver, members=["click"], confirm=approve_action
        )

        with self.assertRaises(BrowserCancelledError):
            toolset.execute(make_click_call(), cancelled=lambda: True)

        self.assertEqual(driver.click_calls, 0)
        self.assertEqual(driver.state_calls, 0)
        self.assertEqual(driver.effects, [])

    async def test_async_pre_dispatch_cancellation_does_not_invoke_driver(self) -> None:
        driver = AsyncMutatingDriver()
        toolset = AsyncBrowserToolset(
            driver, members=["click"], confirm=approve_async_action
        )

        with self.assertRaises(BrowserCancelledError):
            await toolset.execute(make_click_call(), cancelled=lambda: True)

        self.assertEqual(driver.click_calls, 0)
        self.assertEqual(driver.state_calls, 0)
        self.assertEqual(driver.effects, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
