#!/usr/bin/env python3
"""dexarm_selftest —— DexArm 通信自检工具（每项跑 N 次，默认 3 次）。

只读自检（默认，安全）：
    python3 dexarm_selftest.py --port /dev/ttyS2

含运动自检（会移动机械臂，需净空，谨慎）：
    python3 dexarm_selftest.py --port /dev/ttyS2 --motion

结果写入 --out 指定的 JSON 文件，并在 stdout 打印逐项 PASS/FAIL 汇总。
"""

import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dexarm import DexArm, TimeoutError_, CommandError, TransportError, DexArmError


def run_once(fn, **kw):
    try:
        return fn(**kw)
    except (TimeoutError_, CommandError) as e:
        return None, str(e)
    except Exception as e:  # noqa: BLE001
        return None, "%s: %s" % (type(e).__name__, e)
    return None, "no result"


class TestCase:
    def __init__(self, name, fn, validate=None):
        self.name = name
        self.fn = fn
        self.validate = validate or (lambda r: True)

    def run(self, arm):
        ok = True
        detail = []
        for i in range(self.rounds):
            try:
                r = self.fn(arm)
                good = self.validate(r)
                ok = ok and good
                detail.append({"round": i + 1, "ok": bool(good), "result": str(r)[:200]})
            except (TimeoutError_, CommandError) as e:
                # 这类错误后事务归属已不可靠，交由主流程停止整场自检。
                raise
            except DexArmError as e:
                ok = False
                detail.append({"round": i + 1, "ok": False, "error": str(e)})
        return {"name": self.name, "pass": ok, "rounds": self.rounds, "detail": detail}


def build_tests(motion: bool):
    tests = []

    def fw(arm):
        return arm.get_firmware_version()
    tests.append(TestCase("M2010 firmware", fw, lambda r: bool(r) and "Firmware" in r))

    def hw(arm):
        return arm.get_hardware_version()
    tests.append(TestCase("M2011 hardware", hw, lambda r: bool(r) and "Hardware" in r))

    def m115(arm):
        return arm.get_marlin_info()
    tests.append(TestCase("M115 marlin", m115, lambda r: "Marlin" in r))

    def m114(arm):
        x, y, z, e = arm.get_position()
        return (x, y, z, e)
    tests.append(TestCase("M114 position", m114, lambda r: isinstance(r, tuple) and len(r) == 4))

    def m888(arm):
        return arm.send("M888")
    tests.append(TestCase("M888 command ack (not module identity)", m888,
                          lambda r: r.ok))

    def g90(arm):
        arm.send("G90")
        return "G90"
    tests.append(TestCase("G90 absolute", g90, lambda r: r == "G90"))

    def g21(arm):
        arm.send("G21")
        return "G21"
    tests.append(TestCase("G21 mm", g21, lambda r: r == "G21"))

    if motion:
        def home(arm):
            arm.home(timeout_s=60)
            arm.sync(timeout_s=60)
            return arm.get_position()
        tests.append(TestCase("M1112 home", home, lambda r: isinstance(r, tuple)))

        def small_move(arm):
            arm.move_to(x=0, y=250, z=20, feedrate=600)
            arm.sync(timeout_s=60)
            arm.move_to(x=0, y=300, z=0, feedrate=600)
            arm.sync(timeout_s=60)
            return arm.get_position()
        tests.append(TestCase("G1 move+return", small_move, lambda r: isinstance(r, tuple)))

    return tests


def main(argv=None):
    ap = argparse.ArgumentParser(description="DexArm 自检")
    ap.add_argument("--port", default="/dev/ttyS2")
    ap.add_argument("--baud", type=int, default=1000000)
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--motion", action="store_true", help="含运动测试（会移动机械臂）")
    ap.add_argument("--out", default="selftest_result.json")
    args = ap.parse_args(argv)

    tests = build_tests(args.motion)
    for t in tests:
        t.rounds = args.rounds

    arm = DexArm(args.port, baudrate=args.baud)
    report = {"port": args.port, "baud": args.baud, "rounds": args.rounds,
              "motion": args.motion, "tests": []}
    try:
        arm.connect()
        print("connected %s @ %d, rounds=%d%s" % (
            args.port, args.baud, args.rounds, " [MOTION]" if args.motion else ""))
        for t in tests:
            result = t.run(arm)
            report["tests"].append(result)
            status = "PASS" if result["pass"] else "FAIL"
            print("[%s] %s (%d rounds)" % (status, result["name"], result["rounds"]))
            for d in result["detail"]:
                if not d.get("ok"):
                    print("    round %d: %s" % (d["round"], d.get("error", d.get("result"))))
    except TransportError as e:
        print("[FATAL] %s" % e, file=sys.stderr)
        report["fatal"] = str(e)
        return 2
    finally:
        arm.close()

    all_pass = all(t["pass"] for t in report["tests"])
    report["all_pass"] = all_pass
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print("\nSELFTEST %s (%d/%d tests passed) -> %s" % (
        "PASS" if all_pass else "FAIL",
        sum(1 for t in report["tests"] if t["pass"]),
        len(report["tests"]), args.out))
    return 0 if all_pass else 1


if __name__ == "__main__":
    sys.exit(main())
