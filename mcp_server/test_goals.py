"""Run with uv run --with 'mcp>=2.3,<3' python mcp_server/test_goals.py."""

import os
import tempfile
import unittest
from unittest.mock import patch

import httpx
import kcallm_mcp
from mcp.server.mcpserver.exceptions import ToolError


class GoalTools(unittest.IsolatedAsyncioTestCase):
    async def test_preview_confirm_and_report(self) -> None:
        with (
            tempfile.TemporaryDirectory() as root,
            patch.dict(
                os.environ,
                {
                    "KCALLM_DATA_DIR": root,
                    "KCALLM_PRIVATE_DIR": root,
                    "KCALLM_API_KEYS": "",
                    "KCALLM_ALLOWED_HOSTS": "testserver",
                    "KCALLM_DEMO": "0",
                },
            ),
        ):
            from kcallm.app import create_app

            transport = httpx.ASGITransport(app=create_app(include_ai=False))
            client = httpx.AsyncClient
            with (
                patch.object(kcallm_mcp, "headers", return_value={}),
                patch.object(kcallm_mcp, "BASE_URL", "http://testserver"),
                patch.object(
                    httpx, "AsyncClient", side_effect=lambda **kw: client(transport=transport, **kw)
                ),
            ):
                call = kcallm_mcp.server.call_tool
                tools = {t.name for t in await kcallm_mcp.server.list_tools()}
                self.assertTrue({"set_goals", "confirm_goals"} <= tools)
                args = {"date": "2026-01-02"}
                change = {"value": "7.25", "direction": "min"}
                review = await call(
                    "set_goals", {"effective_from": args["date"], "changes": {"fibre": change}}
                )
                data = review.structured_content
                self.assertEqual(data["new"]["fibre"], change)
                self.assertIsNone(data["old"]["fibre"]["value"])
                self.assertIsNone(
                    (await call("get_day", args)).structured_content["goals"]["fibre"]
                )
                with self.assertRaises(ToolError):
                    await call("confirm_goals", {"preview_id": "not-a-preview"})
                token = {"preview_id": data["preview_id"]}
                saved = await call("confirm_goals", token)
                self.assertEqual(saved, await call("confirm_goals", token))
                result = (await call("get_day", args)).structured_content
                self.assertEqual(result["progress"]["fibre"]["status"], "short_by")
                self.assertEqual(result["remaining"]["fibre"], "7.25")


if __name__ == "__main__":
    unittest.main()
