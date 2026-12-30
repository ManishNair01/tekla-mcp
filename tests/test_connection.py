"""The server repairs its link to Tekla before a tool runs, and only when needed."""
import asyncio

from unittest.mock import Mock

import tools


def test_leaves_a_working_link_alone():
    import connection
    repair = Mock()

    connection.check(read=Mock(), repair=repair)

    repair.assert_not_called()


def test_reconnects_when_tekla_can_no_longer_be_read():
    import connection
    repair = Mock()

    connection.check(read=Mock(side_effect=Exception("Cannot find remote object")), repair=repair)

    repair.assert_called_once_with()


def test_a_failed_reconnect_does_not_stop_the_tool():
    import connection

    connection.check(read=Mock(side_effect=Exception), repair=Mock(side_effect=Exception))


def test_checks_the_link_before_a_tool_runs(monkeypatch):
    order = []
    model = Mock()
    model.zoom_to_selection.side_effect = lambda *args: order.append("tool") or 1
    monkeypatch.setattr(tools, "tekla", model)
    server = tools.ServerWithTools("tekla", "")
    server.before_call = lambda: order.append("check")

    asyncio.run(server.call_tool("zoom_to_selection", {}))

    assert order == ["check", "tool"]
