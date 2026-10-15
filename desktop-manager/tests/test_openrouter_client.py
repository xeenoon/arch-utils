#!/usr/bin/env python3
"""Regression coverage for the OpenRouter request payload."""

from __future__ import annotations

import json
import unittest

import openrouter_client


class OpenRouterClientTests(unittest.TestCase):
    def test_qwen_request_ends_with_native_no_think_instruction(self) -> None:
        payload = json.loads(openrouter_client._request_body("Give me one command."))

        self.assertEqual(
            payload["messages"][-1],
            {"role": "user", "content": "Give me one command.\n/no_think"},
        )
        self.assertEqual(payload["reasoning"], {"effort": "none", "exclude": True})


if __name__ == "__main__":
    unittest.main()
