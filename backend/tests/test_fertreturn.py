"""退仓余料交联端到端校验：起真实服务，走通门岗收货、断网续办、直转与入库发料两条路径。

运行：backend/.venv/bin/python tests/test_fertreturn.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8123"
BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CHECKS: list[tuple[str, bool, str]] = []


def check(label, cond, detail=""):
    CHECKS.append((label, bool(cond), detail))
    print(f"[{'PASS' if cond else 'FAIL'}] {label}" + (f" — {detail}" if detail and not cond else ""))


def api(method, path, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        BASE + path, data=data, method=method,
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        return json.loads(exc.read())


def act(module, entry_id, name, remark=None):
    payload = {"action": name}
    if remark:
        payload["remark"] = remark
    return api("POST", f"/api/{module}/{entry_id}/actions", payload)


def create(module, values):
    return api("POST", f"/api/{module}", {"values": values})


def get(module, entry_id):
    return api("GET", f"/api/{module}/{entry_id}")


def storage_locations():
    rows = api("GET", "/api/storage?size=200")["items"]
    return {row["登记编号"]: row["仓号柜号"] for row in rows}


def main():
    grain_locations_before = storage_locations()

    # ---- 1. 施肥记录确认实际用量 ----
    r = create("fertilize", {"施肥日期": "2026-09-05", "肥料种类": "尿素", "用量公斤": "10"})
    check("登记施肥记录", r.get("ok"))
    fert_id = r["entry"]["id"]
    check("新记录退仓待办默认无待办", r["entry"].get("退仓待办") == "无待办")
    r = act("fertilize", fert_id, "确认施肥")
    check("缺实做用量不能确认施肥", not r.get("ok") and "实做用量" in r.get("message", ""), r.get("message"))

    r = create("fertilize", {"施肥日期": "2026-09-05", "肥料种类": "尿素", "用量公斤": "10", "实做用量公斤": "12"})
    over_id = r["entry"]["id"]
    r = act("fertilize", over_id, "确认施肥")
    check("实做大于用量不能确认", not r.get("ok"), r.get("message"))

    r = create("fertilize", {"施肥日期": "2026-09-05", "肥料种类": "尿素", "用量公斤": "10", "实做用量公斤": "6"})
    ok_id = r["entry"]["id"]
    r = act("fertilize", ok_id, "确认施肥")
    check("确认施肥成功", r.get("ok"), r.get("message"))
    check("有余量时退仓待办为待退仓", r["entry"].get("退仓待办") == "待退仓")

    # ---- 2. 登记交联：实做用去的料不能列为余肥 ----
    r = create("fertreturn", {"交联编号": "FRET-1000", "施肥编号": "FERT-0001", "余肥公斤": "1", "封签号": "S1"})
    check("未确认实际用量不能登记交联", not r.get("ok") and "实际用量" in r.get("message", ""), r.get("message"))
    r = create("fertreturn", {"交联编号": "FRET-1000", "施肥编号": "FERT-0003", "余肥公斤": "25", "封签号": "S1"})
    check("余肥超过用量与实做差值被拒", not r.get("ok") and "实做用去的料不能列为余肥" in r.get("message", ""), r.get("message"))
    r = create("fertreturn", {"交联编号": "FRET-1001", "施肥编号": "FERT-0003", "余肥公斤": "8", "封签号": "SEAL-9001", "肥料种类": "复合肥"})
    check("登记交联成功", r.get("ok"), r.get("message"))
    link_id = r["entry"]["id"]
    check("交联默认仓管核验未核验", r["entry"].get("仓管核验") == "未核验")
    check("登记后施肥退仓待办为退仓办理中", get("fertilize", 3).get("退仓待办") == "退仓办理中")
    r = create("fertreturn", {"交联编号": "FRET-1001", "施肥编号": "FERT-0003", "余肥公斤": "8", "封签号": "SEAL-9001"})
    check("断网重试同交联编号不重复落账", r.get("ok") and r["entry"]["id"] == link_id, r.get("message"))
    rows = api("GET", "/api/fertreturn?size=200")["items"]
    check("交联编号唯一", sum(1 for row in rows if row["交联编号"] == "FRET-1001") == 1)

    # ---- 3. 直转路径：仓管核验 + 新田领用 + 门岗直转（种子 FRET-0001 门岗暂存） ----
    r = act("fertreturn", 1, "门岗直转")
    check("仓管未核验不能直转", not r.get("ok") and "仓管未核验" in r.get("message", ""), r.get("message"))
    r = act("fertreturn", 1, "仓管核验")
    check("仓管核验门岗签收、重量和封签", r.get("ok") and r["entry"].get("仓管核验") == "已核验", r.get("message"))
    r = act("fertreturn", 1, "门岗直转")
    check("新田未提交领用不能直转", not r.get("ok") and "领用" in r.get("message", ""), r.get("message"))
    r = act("fertreturn", 1, "登记领用", remark="FIEL-0009")
    check("新田提交领用落账", r.get("ok") and r["entry"].get("领用田块") == "FIEL-0009", r.get("message"))
    r = act("fertreturn", 1, "门岗直转")
    check("门岗直转成功", r.get("ok") and r["entry"].get("status") == "已直转", r.get("message"))
    check("直转后实物持有人为新领料人", r["entry"].get("实物持有人") == "FIEL-0009")
    check("直转发料结果回写施肥退仓待办", get("fertilize", 3).get("退仓待办") == "已办结·门岗直转")
    for name in ("移入待验区", "仓管验收", "仓库发料"):
        r = act("fertreturn", 1, name)
        check(f"已直转后{name}被拒（同一袋只发一次）", not r.get("ok"), r.get("message"))

    # ---- 4. 正式入库路径：门岗收货 → 断网重试 → 待验区 → 验收 → 发料 ----
    r = act("fertreturn", link_id, "门岗收货", remark="2026-09-05 09:00")
    check("门岗收货登记实交时间", r.get("ok") and r["entry"].get("实物持有人") == "门岗", r.get("message"))
    check("实交时间已存", r["entry"].get("实交时间") == "2026-09-05 09:00")
    r = act("fertreturn", link_id, "门岗收货", remark="2026-09-05 09:05")
    check("回复中断后重复门岗收货不重复落账", r.get("ok") and r["entry"].get("实交时间") == "2026-09-05 09:00", r.get("message"))
    r = act("fertreturn", link_id, "重试入库")
    check("恢复联网后用原交联重试入库", r.get("ok") and r["entry"].get("status") == "待验区", r.get("message"))
    storages = api("GET", "/api/storage?size=200")["items"]
    linked = [s for s in storages if "退仓余料交联FRET-1001" in s.get("备注说明", "")]
    check("重新打开仓储待办", len(linked) == 1 and linked[0]["status"] == "待确认")
    check("仓储待办不占用粮食库位", linked and linked[0]["仓号柜号"] == "待验区·余肥")
    storage_id = linked[0]["id"]
    r = act("storage", storage_id, "确认入库")
    check("仓储记录须凭交联验收，不能直接确认入库", not r.get("ok"), r.get("message"))
    r = act("fertreturn", link_id, "门岗直转")
    check("验收完成前门岗不能自行发给下一田", not r.get("ok"), r.get("message"))
    r = act("fertreturn", link_id, "登记领用", remark="FIEL-0007")
    check("验收前只保留领料申请", r.get("ok") and r["entry"].get("status") == "待验区", r.get("message"))
    r = act("fertreturn", link_id, "仓管验收")
    check("仓管验收核对实收和去向", r.get("ok") and r["entry"].get("status") == "已入库", r.get("message"))
    check("仓储待办确认入库", get("storage", storage_id).get("status") == "已确认")
    r = act("fertreturn", link_id, "仓库发料")
    check("从可领库存发料", r.get("ok") and r["entry"].get("status") == "已发料", r.get("message"))
    check("入库发料结果回写施肥退仓待办", get("fertilize", 3).get("退仓待办") == "已办结·仓库发料")
    r = act("fertreturn", link_id, "仓库发料")
    check("已发料后不能重复发料", not r.get("ok"), r.get("message"))

    # ---- 5. 封签异常须仓管复核 ----
    r = act("fertreturn", 3, "门岗收货", remark="2026-09-05 10:00")
    check("第三袋门岗收货", r.get("ok"), r.get("message"))
    r = act("fertreturn", 3, "封签异常")
    check("封签异常转待复核", r.get("ok") and r["entry"].get("status") == "待复核", r.get("message"))
    r = act("fertreturn", 3, "移入待验区")
    check("封签异常未复核不能入库", not r.get("ok"), r.get("message"))
    r = act("fertreturn", 3, "仓管复核")
    check("仓管复核通过回到门岗暂存", r.get("ok") and r["entry"].get("status") == "门岗暂存", r.get("message"))
    r = act("fertreturn", 3, "登记领用", remark="FIEL-0005")
    r = act("fertreturn", 3, "门岗直转")
    check("复核通过后可直转", r.get("ok") and r["entry"].get("status") == "已直转", r.get("message"))

    # ---- 6. 并发：仓管办入库与下一田领料同时提交，同一袋只能发出一次 ----
    r = create("fertreturn", {"交联编号": "FRET-1002", "施肥编号": "FERT-0003", "余肥公斤": "8", "封签号": "SEAL-9002"})
    race_id = r["entry"]["id"]
    act("fertreturn", race_id, "门岗收货", remark="2026-09-05 11:00")
    act("fertreturn", race_id, "仓管核验")
    act("fertreturn", race_id, "登记领用", remark="FIEL-0010")
    results = {}

    def race(tag, name):
        results[tag] = act("fertreturn", race_id, name)

    threads = [
        threading.Thread(target=race, args=("入库", "移入待验区")),
        threading.Thread(target=race, args=("直转", "门岗直转")),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    wins = [tag for tag, res in results.items() if res.get("ok")]
    check("并发提交只有一笔成功", len(wins) == 1, json.dumps(results, ensure_ascii=False))
    final = get("fertreturn", race_id)
    check("交联最终状态唯一", final.get("status") in ("待验区", "已直转"), final.get("status"))

    # ---- 7. 粮食库位不因余肥办理变动 ----
    grain_locations_after = storage_locations()
    check("粮食库位未变动", all(
        grain_locations_after.get(no) == loc
        for no, loc in grain_locations_before.items()
    ), json.dumps({"before": grain_locations_before, "after": grain_locations_after}, ensure_ascii=False))

    # ---- 8. 跨模块联动视图 ----
    r = api("GET", "/api/business/fertilize-return/3")
    check("退仓余料联动视图", r.get("ok") and r.get("可退余量公斤") == 24.0, json.dumps(r, ensure_ascii=False))
    check("联动视图含交联记录", any(x.get("交联编号") == "FRET-0001" for x in r.get("交联记录", [])))

    failed = [label for label, ok, _ in CHECKS if not ok]
    print(f"\n共 {len(CHECKS)} 项校验，失败 {len(failed)} 项")
    return 1 if failed else 0


def serve(db_path):
    env = dict(os.environ, WORKBENCH_DB=db_path)
    return subprocess.Popen(
        [os.path.join(BACKEND, ".venv", "bin", "uvicorn"), "app.main:app",
         "--host", "127.0.0.1", "--port", "8123"],
        cwd=BACKEND, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        proc = serve(os.path.join(tmp, "test.sqlite3"))
        try:
            for _ in range(50):
                try:
                    with urllib.request.urlopen(BASE + "/api/health", timeout=1):
                        break
                except OSError:
                    time.sleep(0.2)
            else:
                print("服务未能启动")
                sys.exit(1)
            sys.exit(main())
        finally:
            proc.terminate()
            proc.wait()
