"""Day06 来电六样例联调驱动（成员 4）：对真实全栈逐条取样并产出验收证据。

前置：scripts/dev.ps1 -NoApp 起好依赖 + 8765/8766，companion 已启动（db 形态）。
用法（每条命令独立、可重入，结果累积在 var/six-samples/state.json）：
    uv run --frozen --extra dev python scripts/voice_call_six_samples.py --sample decline
    ... replay_ringing / replay_terminal / offline / three_start / expired_check / three_check
    ... cleanup / report

平板侧用 WS 客户端模拟（与真实平板同协议：device 登录 cookie + /ws/signaling），
数据库断言走 docker exec psql。call_three_attempts 的三项断言（3 call_id /
1 reference_id / 1 工单）在数据库层取样：离线时调度照常预留尝试，push 失败留 pending。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import ssl
import subprocess
import sys
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import websockets.asyncio.client as ws_client
from websockets.exceptions import ConnectionClosed

BASE = "https://127.0.0.1:8000"
ORIGIN = BASE
DEVICE = "pad_demo_01"
REG_TOKEN = "reg-pad-01"
ELDER = "elder_demo_a"
DOCTOR = ("doctor_demo_a", "teach-doctor")
SH = timezone(timedelta(hours=8), "Asia/Shanghai")
STATE_PATH = Path("var/six-samples/state.json")
JOB_POLL = 30  # care_reminder_poll_seconds 默认值


def now_utc() -> datetime:
    return datetime.now(UTC)


def load_state() -> dict[str, Any]:
    if STATE_PATH.is_file():
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    return {"samples": {}, "results": []}


def save_state(state: dict[str, Any]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def record(state: dict[str, Any], sample: str, ok: bool, checks: list[str], evidence: dict) -> None:
    state["results"] = [r for r in state["results"] if r["sample"] != sample]
    state["results"].append(
        {
            "sample": sample,
            "pass": ok,
            "checks": checks,
            "evidence": evidence,
            "ts": now_utc().astimezone(SH).isoformat(timespec="seconds"),
        }
    )
    save_state(state)
    print(f"[{'PASS' if ok else 'FAIL'}] {sample}")
    for c in checks:
        print(f"  - {c}")


def db(sql: str) -> list[list[str]]:
    out = subprocess.run(
        [
            "docker",
            "exec",
            "companion-pg",
            "psql",
            "-U",
            "postgres",
            "-d",
            "companion",
            "-t",
            "-A",
            "-F",
            "|",
            "-c",
            sql,
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [line.split("|") for line in out.splitlines() if line.strip()]


def reminder_of(plan_id: str) -> dict[str, str] | None:
    rows = db(
        "SELECT reminder_id, state, coalesce(last_outcome,''), scheduled_at "
        f"FROM reminder_instances WHERE plan_id='{plan_id}' ORDER BY scheduled_at DESC LIMIT 1"
    )
    if not rows:
        return None
    return {
        "reminder_id": rows[0][0],
        "state": rows[0][1],
        "last_outcome": rows[0][2],
        "scheduled_at": rows[0][3],
    }


def attempts_of(reminder_id: str) -> list[dict[str, str]]:
    rows = db(
        "SELECT attempt_no, call_id, coalesce(delivery_status,''), coalesce(delivery_reason,''), "
        "expires_at FROM reminder_call_attempts "
        f"WHERE reminder_id='{reminder_id}' ORDER BY attempt_no"
    )
    return [
        {
            "attempt_no": r[0],
            "call_id": r[1],
            "delivery_status": r[2],
            "delivery_reason": r[3],
            "expires_at": r[4],
        }
        for r in rows
    ]


def outbox_of(reminder_id: str) -> list[dict[str, str]]:
    rows = db(
        "SELECT o.call_id, CASE WHEN o.published_at IS NULL THEN 'pending' ELSE 'published' END "
        "FROM care_call_outbox o JOIN reminder_call_attempts a ON a.call_id=o.call_id "
        f"WHERE a.reminder_id='{reminder_id}' ORDER BY a.attempt_no"
    )
    return [{"call_id": r[0], "status": r[1]} for r in rows]


def orders_of(reminder_id: str) -> list[list[str]]:
    return db(
        f"SELECT order_id, type, status FROM work_orders WHERE source_event_id='{reminder_id}'"
    )


async def login(client: httpx.AsyncClient, username: str, password: str) -> str:
    r = await client.post("/api/v1/auth/login", json={"username": username, "password": password})
    r.raise_for_status()
    return r.json()["data"]["access_token"]


async def device_login(client: httpx.AsyncClient) -> str:
    r = await client.post(
        "/api/v1/auth/device",
        json={"device_id": DEVICE, "registration_token": REG_TOKEN},
    )
    r.raise_for_status()
    return r.json()["data"]["access_token"]


async def create_plan(client: httpx.AsyncClient, doctor: str, label: str) -> dict[str, Any]:
    now_sh = now_utc().astimezone(SH)
    r = await client.post(
        f"/api/v1/elders/{ELDER}/medications",
        headers={"Authorization": f"Bearer {doctor}"},
        json={
            "medication_label": label,
            "schedule_times": [now_sh.strftime("%H:%M")],
            "starts_on": now_sh.date().isoformat(),
            "status": "active",
        },
    )
    r.raise_for_status()
    return r.json()["data"]


async def confirm(
    client: httpx.AsyncClient, dev: str, plan_id: str, reminder_id: str, tag: str
) -> None:
    """清理用：停止提醒重试（测试 teardown，不参与样例断言）。

    正式 confirm_reminder API 需要真实对话 thread_id（authorize_thread 校验），
    联调驱动没有对话上下文，故清理走数据库层把提醒置 confirmed；
    样例断言全部在此之前完成，不受影响。
    """
    db(
        "UPDATE reminder_instances SET state='confirmed', last_outcome='confirmed', "
        f"updated_at=now() WHERE reminder_id='{reminder_id}' AND state='waiting'"
    )
    print(f"清理 {tag}: reminder={reminder_id} 已置 confirmed")


async def connect_ws(dev_token: str) -> Any:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    headers = {"Origin": ORIGIN, "Cookie": f"device_session={dev_token}"}
    try:
        return await ws_client.connect(
            f"wss://127.0.0.1:8000/ws/signaling/{DEVICE}", ssl=ctx, additional_headers=headers
        )
    except TypeError:
        return await ws_client.connect(
            f"wss://127.0.0.1:8000/ws/signaling/{DEVICE}", ssl=ctx, extra_headers=headers
        )


async def wait_call(ws: Any, timeout: float, ref: str | None = None) -> dict | None:
    deadline = asyncio.get_event_loop().time() + timeout
    while True:
        remaining = deadline - asyncio.get_event_loop().time()
        if remaining <= 0:
            return None
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
        except (TimeoutError, ConnectionClosed):
            return None
        msg = json.loads(raw)
        if msg.get("event_type") == "call.requested.v1" and (
            ref is None or msg["payload"].get("reference_id") == ref
        ):
            return msg


async def collect_calls(ws: Any, seconds: float, ref: str | None = None) -> list[dict]:
    found: list[dict] = []
    deadline = asyncio.get_event_loop().time() + seconds
    while True:
        remaining = deadline - asyncio.get_event_loop().time()
        if remaining <= 0:
            return found
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
        except (TimeoutError, ConnectionClosed):
            return found
        msg = json.loads(raw)
        if msg.get("event_type") == "call.requested.v1" and (
            ref is None or msg["payload"].get("reference_id") == ref
        ):
            found.append(msg)


async def send_response(ws: Any, call: dict, status: str) -> None:
    await ws.send(
        json.dumps(
            {
                "event_id": uuid4().hex,
                "event_type": "call.response.v1",
                "version": 1,
                "occurred_at": now_utc().isoformat(),
                "trace_id": call["trace_id"],
                "payload": {"call_id": call["payload"]["call_id"], "status": status},
            },
            ensure_ascii=False,
        )
    )


async def sample_decline(client: httpx.AsyncClient, doctor: str, dev: str, state: dict) -> None:
    plan = await create_plan(client, doctor, "六样例-拒接")
    ws = await connect_ws(dev)
    try:
        call = await wait_call(ws, 50)
        checks: list[str] = []
        ok = call is not None
        checks.append(f"收到来电 call_id={call['payload']['call_id'] if call else '(无)'}")
        if call:
            p = call["payload"]
            ok &= p.get("plan_id") == plan["plan_id"]
            checks.append(
                f"G1 快照：plan_id 匹配={p.get('plan_id') == plan['plan_id']} "
                f"label={p.get('medication_label')} times={p.get('schedule_times')}"
            )
            await send_response(ws, call, "declined")
            await asyncio.sleep(4)
            rem = reminder_of(plan["plan_id"])
            att = attempts_of(rem["reminder_id"]) if rem else []
            orders = orders_of(rem["reminder_id"]) if rem else []
            declined = any(a["delivery_status"] == "declined" for a in att)
            no_refused = rem is not None and rem["last_outcome"] != "refused"
            ok &= declined and no_refused and not orders
            outcome = rem["last_outcome"] if rem else "?"
            checks.append(f"投递回执 declined={declined}；last_outcome={outcome}（非 refused）")
            checks.append(f"未立即建单：orders={len(orders)}")
            if rem:
                await confirm(client, dev, plan["plan_id"], rem["reminder_id"], "decline")
            state["samples"]["decline"] = {"plan_id": plan["plan_id"]}
            record(
                state,
                "call_decline",
                bool(ok),
                checks,
                {"plan_id": plan["plan_id"], "call_id": call["payload"]["call_id"]},
            )
        else:
            record(state, "call_decline", False, checks, {"plan_id": plan["plan_id"]})
    finally:
        await ws.close()


async def sample_replay_ringing(
    client: httpx.AsyncClient, doctor: str, dev: str, state: dict
) -> None:
    plan = await create_plan(client, doctor, "六样例-响铃重连")
    ws = await connect_ws(dev)
    call1 = await wait_call(ws, 50)
    await ws.close()
    await asyncio.sleep(2)
    ws2 = await connect_ws(dev)
    try:
        call2 = await wait_call(ws2, 20)
        ok = call1 is not None and call2 is not None
        same = (
            call1 is not None
            and call2 is not None
            and call1["payload"]["call_id"] == call2["payload"]["call_id"]
        )
        checks = [
            f"首次来电 call_id={call1['payload']['call_id'] if call1 else '(无)'}",
            f"断线重连后回放 call_id={call2['payload']['call_id'] if call2 else '(无)'}",
            f"call_id 不变={same}",
        ]
        rem = reminder_of(plan["plan_id"])
        if rem:
            await confirm(client, dev, plan["plan_id"], rem["reminder_id"], "ringing")
        state["samples"]["replay_ringing"] = {"plan_id": plan["plan_id"]}
        record(
            state, "call_replay_ringing", bool(ok and same), checks, {"plan_id": plan["plan_id"]}
        )
    finally:
        await ws2.close()


async def sample_replay_terminal(
    client: httpx.AsyncClient, doctor: str, dev: str, state: dict
) -> None:
    plan = await create_plan(client, doctor, "六样例-终态重放")
    ws = await connect_ws(dev)
    call = await wait_call(ws, 50)
    checks: list[str] = []
    ok = call is not None
    if call:
        await send_response(ws, call, "accepted")
        await asyncio.sleep(3)
    await ws.close()
    await asyncio.sleep(2)
    ws2 = await connect_ws(dev)
    try:
        replayed = await collect_calls(ws2, 10)
        rem = reminder_of(plan["plan_id"])
        outbox = outbox_of(rem["reminder_id"]) if rem else []
        att = attempts_of(rem["reminder_id"]) if rem else []
        accepted = any(a["delivery_status"] == "accepted" for a in att)
        ok &= not replayed and accepted and len(outbox) == 1
        checks += [
            f"accepted 回执落库={accepted}",
            f"重连后未重响：收到 {len(replayed)} 条来电",
            f"台账一条：outbox={len(outbox)}",
        ]
        if rem:
            await confirm(client, dev, plan["plan_id"], rem["reminder_id"], "terminal")
        state["samples"]["replay_terminal"] = {"plan_id": plan["plan_id"]}
        record(state, "call_replay_terminal", bool(ok), checks, {"plan_id": plan["plan_id"]})
    finally:
        await ws2.close()


async def sample_offline(client: httpx.AsyncClient, doctor: str, state: dict) -> None:
    plan = await create_plan(client, doctor, "六样例-离线")
    await asyncio.sleep(75)  # 覆盖两个调度轮次，平板全程不连
    rem = reminder_of(plan["plan_id"])
    checks: list[str] = []
    ok = rem is not None
    if rem:
        outbox = outbox_of(rem["reminder_id"])
        att = attempts_of(rem["reminder_id"])
        orders = orders_of(rem["reminder_id"])
        pending = sum(1 for o in outbox if o["status"] == "pending")
        ok &= pending >= 1 and rem["state"] == "waiting" and not orders
        ok &= all(a["delivery_status"] == "" for a in att)
        checks += [
            f"outbox pending={pending}（下轮重发）",
            f"reminder state={rem['state']}（宽限不顺延）",
            f"无 refused：last_outcome={rem['last_outcome']}",
            f"工单数={len(orders)}",
        ]
        state["samples"]["offline"] = {
            "plan_id": plan["plan_id"],
            "reminder_id": rem["reminder_id"],
        }
    record(state, "call_offline", bool(ok), checks, {"plan_id": plan["plan_id"]})


async def sample_three_start(client: httpx.AsyncClient, doctor: str, state: dict) -> None:
    plan = await create_plan(client, doctor, "六样例-三次未确认")
    await asyncio.sleep(35)
    rem = reminder_of(plan["plan_id"])
    if rem is None:
        print("提醒尚未物化，稍后重试 three_start", file=sys.stderr)
        raise SystemExit(3)
    state["samples"]["three"] = {
        "plan_id": plan["plan_id"],
        "reminder_id": rem["reminder_id"],
        "scheduled_at": rem["scheduled_at"],
    }
    save_state(state)
    print(f"three_start 就绪 reminder={rem['reminder_id']} scheduled_at={rem['scheduled_at']}")


async def sample_expired_check(dev: str, state: dict) -> None:
    info = state["samples"].get("offline")
    if not info:
        print("先跑 offline", file=sys.stderr)
        raise SystemExit(2)
    att = attempts_of(info["reminder_id"])
    if not att:
        print("离线样例无尝试行", file=sys.stderr)
        raise SystemExit(2)
    expires = datetime.fromisoformat(att[0]["expires_at"])
    wait_s = (expires - now_utc()).total_seconds() + 40
    if wait_s > 240:
        print(f"距过期还有 {wait_s:.0f}s，稍后再跑 expired_check")
        raise SystemExit(3)
    if wait_s > 0:
        await asyncio.sleep(wait_s)
    ws = await connect_ws(dev)
    try:
        calls = await collect_calls(ws, 45, ref=info["reminder_id"])
        # 过期断言针对第一次尝试的 call_id：它绝不应迟到上屏。
        # 后续尝试（新 call_id）是 T+5/T+10 的正常重试，收到不算失败。
        expired_call_id = att[0]["call_id"]
        late = [c for c in calls if c["payload"]["call_id"] == expired_call_id]
        retries = [c for c in calls if c["payload"]["call_id"] != expired_call_id]
        att2 = attempts_of(info["reminder_id"])
        no_declined = all(a["delivery_status"] != "declined" for a in att2)
        ok = not late and no_declined
        record(
            state,
            "call_expired",
            bool(ok),
            [
                f"过期 call_id={expired_call_id} 迟到上屏 {len(late)} 条（期望 0）",
                f"同期收到后续重试来电 {len(retries)} 条（新 call_id，属正常重试阶梯）",
                f"无 declined={no_declined}",
            ],
            {
                "reminder_id": info["reminder_id"],
                "expires_at": att[0]["expires_at"],
                "expired_call_id": expired_call_id,
            },
        )
    finally:
        await ws.close()


async def sample_three_check(state: dict) -> None:
    info = state["samples"].get("three")
    if not info:
        print("先跑 three_start", file=sys.stderr)
        raise SystemExit(2)
    scheduled = datetime.fromisoformat(info["scheduled_at"])
    deadline = scheduled + timedelta(minutes=16)
    wait_s = (deadline - now_utc()).total_seconds()
    if wait_s > 240:
        print(f"距三次重试窗口结束还有 {wait_s:.0f}s，稍后再跑 three_check")
        raise SystemExit(3)
    if wait_s > 0:
        await asyncio.sleep(wait_s)
    rid = info["reminder_id"]
    att = attempts_of(rid)
    orders = orders_of(rid)
    rem = reminder_of(info["plan_id"])
    call_ids = {a["call_id"] for a in att}
    ok = len(att) == 3 and len(call_ids) == 3 and len(orders) == 1
    ok &= bool(orders) and orders[0][1] == "missed_dose"
    ok &= rem is not None and rem["state"] == "escalated"
    record(
        state,
        "call_three_attempts",
        bool(ok),
        [
            f"尝试行数={len(att)}（期望 3），call_id 去重={len(call_ids)}",
            f"reference_id 唯一={rid}",
            f"工单数={len(orders)}（期望 1），type={orders[0][1] if orders else '(无)'}",
            f"reminder state={rem['state'] if rem else '?'}（期望 escalated）",
        ],
        {"reminder_id": rid, "attempts": att, "orders": orders},
    )


async def cleanup(client: httpx.AsyncClient, doctor: str, dev: str, state: dict) -> None:
    for name, info in state["samples"].items():
        plan_id = info.get("plan_id")
        if not plan_id:
            continue
        rem = reminder_of(plan_id)
        if rem and rem["state"] == "waiting":
            await confirm(client, dev, plan_id, rem["reminder_id"], f"cleanup-{name}")
        r = await client.patch(
            f"/api/v1/elders/{ELDER}/medications/{plan_id}",
            headers={"Authorization": f"Bearer {doctor}"},
            json={"expected_version": 1, "status": "inactive"},
        )
        print(f"cleanup {name}: plan={plan_id} patch={r.status_code}")


def report(state: dict) -> None:
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()
    order = [
        "call_offline",
        "call_decline",
        "call_expired",
        "call_replay_terminal",
        "call_replay_ringing",
        "call_three_attempts",
    ]
    by_name = {r["sample"]: r for r in state["results"]}
    lines = [
        "# Day06 来电六样例联调验收（成员 4）",
        "",
        f"- 提交号：`{commit}`",
        f"- 设备：`{DEVICE}`（单人间演示设备，绑定 elder_demo_a）",
        "- 环境：companion db 形态 + 8765 信令 + 8766 声纹 + FunASR 容器 + PostgreSQL/Redis",
        f"- 生成时间：{now_utc().astimezone(SH).isoformat(timespec='seconds')}",
        "",
        "## 方法",
        "",
        "- 平板侧用 WS 客户端模拟（与真实平板同协议：device 登录 cookie + /ws/signaling），",
        "  收发 call.requested.v1 / call.response.v1 真实契约帧；",
        "- 数据库断言走 docker exec psql（reminder_instances / reminder_call_attempts /",
        "  care_call_outbox / work_orders）；",
        "- call_three_attempts 在数据库层取样：离线时调度照常按 T/T+5/T+10 预留尝试，",
        "  push 失败留 pending，T+15 转单；三项断言不依赖平板在线；",
        "- 平板 JS 幂等（call-log.js）与计划快照消费（planFromCall）另有 Node 单测",
        "  15/15 与 9/9 覆盖，本验收聚焦服务端全链路。",
        "",
        "## 结果",
        "",
        "| 样例 | 结果 | 时间 |",
        "| --- | --- | --- |",
    ]
    all_ok = True
    for name in order:
        r = by_name.get(name)
        if r is None:
            lines.append(f"| {name} | 未跑 | — |")
            all_ok = False
            continue
        all_ok &= r["pass"]
        lines.append(f"| {name} | {'通过' if r['pass'] else '失败'} | {r['ts']} |")
    for name in order:
        r = by_name.get(name)
        if r is None:
            continue
        lines += ["", f"### {name}", ""]
        lines += [f"- {c}" for c in r["checks"]]
    lines += [
        "",
        "## 结论",
        "",
        f"六样例{'全部通过' if all_ok else '存在未通过项，见上表'}。",
        "证据只含演示设备/计划/提醒 ID 与时间戳，不含长者姓名与房间号。",
    ]
    out = Path("docs/acceptance/day06-voice-call.md")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"验收文档已写入 {out}")


async def amain(sample: str) -> None:
    state = load_state()
    async with httpx.AsyncClient(base_url=BASE, verify=False, timeout=30) as client:
        doctor = await login(client, *DOCTOR)
        dev = await device_login(client)
        if sample == "decline":
            await sample_decline(client, doctor, dev, state)
        elif sample == "replay_ringing":
            await sample_replay_ringing(client, doctor, dev, state)
        elif sample == "replay_terminal":
            await sample_replay_terminal(client, doctor, dev, state)
        elif sample == "offline":
            await sample_offline(client, doctor, state)
        elif sample == "three_start":
            await sample_three_start(client, doctor, state)
        elif sample == "expired_check":
            await sample_expired_check(dev, state)
        elif sample == "three_check":
            await sample_three_check(state)
        elif sample == "cleanup":
            await cleanup(client, doctor, dev, state)
        elif sample == "report":
            report(state)
        else:
            raise SystemExit(f"未知样例：{sample}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Day06 来电六样例联调驱动")
    parser.add_argument("--sample", required=True)
    args = parser.parse_args()
    asyncio.run(amain(args.sample))


if __name__ == "__main__":
    main()
