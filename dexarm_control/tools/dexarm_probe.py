#!/usr/bin/env python3
"""dexarm_probe —— DexArm 只读查询工具（不归位、不运动）。

依次发送 M115 / M2010 / M2011 / M114 / M888，逐条等待 ok 并打印原始返回。
用于首次连通性验证。安全：所有命令都是只读查询。

用法：
    python3 dexarm_probe.py [--port /dev/ttyS2] [--baud 1000000] [--rounds 1]
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dexarm import DexArm, TimeoutError_, CommandError, TransportError

QUERIES = ["M115", "M2010", "M2011", "M114", "M888"]


def main(argv=None):
    ap = argparse.ArgumentParser(description="DexArm 只读查询工具")
    ap.add_argument("--port", default="/dev/ttyS2")
    ap.add_argument("--baud", type=int, default=1000000)
    ap.add_argument("--rounds", type=int, default=1, help="每条命令重复次数")
    ap.add_argument("--timeout", type=float, default=5.0)
    args = ap.parse_args(argv)

    arm = DexArm(args.port, baudrate=args.baud)
    failures = 0
    try:
        arm.connect()
        print("connected %s @ %d" % (args.port, args.baud))
        for rnd in range(args.rounds):
            print("\n===== round %d =====" % (rnd + 1))
            for cmd in QUERIES:
                try:
                    resp = arm.send(cmd, timeout_s=args.timeout)
                    print(">>> %s" % cmd)
                    for line in resp.lines:
                        print("    %s" % line)
                    if not resp.ok:
                        print("    [WARN] no explicit ok line")
                        failures += 1
                except TimeoutError_ as e:
                    print(">>> %s [TIMEOUT] %s" % (cmd, e))
                    failures += 1
                except CommandError as e:
                    print(">>> %s [ERROR] %s" % (cmd, e))
                    failures += 1
    except TransportError as e:
        print("[FATAL] %s" % e, file=sys.stderr)
        return 2
    finally:
        arm.close()

    print("\nPROBE %s (%d failure(s))" % ("PASS" if failures == 0 else "FAIL", failures))
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
