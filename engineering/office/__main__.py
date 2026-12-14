"""Launch the opt-in Feishu worker alongside an already running DBFox sidecar."""
from __future__ import annotations

import argparse
from contextlib import closing
import json
import logging
import os
from pathlib import Path
import threading

from .adapters import FeishuDelivery, SidecarAgent
from .bridge import Binding, Bridge, key_for


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path, help="Local operator-owned JSON file")
    parser.add_argument("state", type=Path, help="Private SQLite state file")
    args = parser.parse_args()
    config = json.loads(args.config.read_text(encoding="utf-8"))
    bindings = [Binding(**row) for row in config["bindings"]]
    if not bindings or len({b.tenant for b in bindings}) != 1:
        parser.error("configure at least one binding, all belonging to one tenant")

    import lark_oapi as lark

    app_id, app_secret = os.environ["FEISHU_APP_ID"], os.environ["FEISHU_APP_SECRET"]
    model = config.get("model", {})
    agent = SidecarAgent(
        config["sidecar"], os.environ["DBFOX_ENGINE_TOKEN"],
        llm_credential_id=model.get("credential_id"), model_name=model.get("name"),
        api_base=model.get("api_base"),
    )
    delivery = FeishuDelivery(lark.Client.builder().app_id(app_id).app_secret(app_secret)
                              .log_level(lark.LogLevel.ERROR).build())

    result_cards = config.get("result_cards") is True

    def open_bridge() -> Bridge:
        return Bridge(args.state, bindings, agent, delivery, result_cards=result_cards)

    def receive(event) -> None:
        bridge = open_bridge()
        with closing(bridge.db):
            bridge.ingest(json.loads(lark.JSON.marshal(event)))

    def receive_action(event):
        from lark_oapi.event.callback.model.p2_card_action_trigger import P2CardActionTriggerResponse

        bridge = open_bridge()
        with closing(bridge.db):
            accepted = bridge.ingest_card_action(json.loads(lark.JSON.marshal(event)))
        return P2CardActionTriggerResponse({"toast": {
            "type": "success" if accepted else "error",
            "content": "已提交到原工作台会话。" if accepted else "操作不可用，可能已处理或过期。",
        }})

    stopping = threading.Event()

    def run() -> None:
        bridge = open_bridge()
        try:
            while not stopping.is_set():
                bridge.tick()
                stopping.wait(1)
        except Exception:
            logging.error("Office worker stopped; inspect the local state before restarting.")
            stopping.set()
        finally:
            bridge.db.close()

    init = open_bridge()
    try:
        configured = set()
        for s in config.get("schedules", []):
            scope = bindings[s["binding_index"]]
            name = key_for(s["name"], init.snapshot(scope), s["text"], s["first_unix"], s["period_seconds"])
            configured.add(name)
            existing = init.db.execute("SELECT key FROM schedule WHERE key=?", (name,)).fetchone()
            if not existing:
                init.schedule(name, scope, s["text"], s["first_unix"], s["period_seconds"])
        for row in init.db.execute("SELECT key FROM schedule").fetchall():
            if row["key"] not in configured:
                init.remove_schedule(row["key"])
    finally:
        init.db.close()

    dispatcher = lark.EventDispatcherHandler.builder("", "").register_p2_im_message_receive_v1(receive)
    if result_cards:
        dispatcher.register_p2_card_action_trigger(receive_action)
    handler = dispatcher.build()
    connection = lark.ws.Client(app_id, app_secret, event_handler=handler,
                                log_level=lark.LogLevel.ERROR)
    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    try:
        connection.start()
    finally:
        stopping.set()
        worker.join()
        agent.client.close()


if __name__ == "__main__":
    main()
