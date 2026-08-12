#!/usr/bin/env python3
"""
Command-line interface to ClusterClient. Lets you get/set/delete keys and
inspect cluster state without writing Python.

Usage:
    python cli.py set user:1 alice
    python cli.py set user:1 alice --ex 60
    python cli.py get user:1
    python cli.py delete user:1
    python cli.py status
    python cli.py which-nodes user:1
    python cli.py repl                 # interactive shell

Exit codes: 0 on success, 1 on a handled cluster error (node down,
replication failure), 2 on bad usage (argparse default).
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from cluster import ClusterClient
from exceptions import NodeUnavailableError, ReplicationWriteError


def cmd_get(cache: ClusterClient, args) -> int:
    try:
        value = cache.get(args.key)
    except NodeUnavailableError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    if value is None:
        print(f"(nil) -- key {args.key!r} not found")
    else:
        print(value)
    return 0


def cmd_set(cache: ClusterClient, args) -> int:
    try:
        cache.set(args.key, args.value, ex=args.ex)
    except ReplicationWriteError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print("OK")
    return 0


def cmd_delete(cache: ClusterClient, args) -> int:
    try:
        cache.delete(args.key)
    except ReplicationWriteError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print("OK")
    return 0


def cmd_status(cache: ClusterClient, args) -> int:
    for node_id, alive in cache.cluster_status().items():
        print(f"{node_id}: {'UP' if alive else 'DOWN'}")
    return 0


def cmd_which_nodes(cache: ClusterClient, args) -> int:
    nodes = cache.which_nodes(args.key)
    print(f"primary={nodes[0]} replicas={nodes[1:]}")
    return 0


def cmd_repl(cache: ClusterClient, args) -> int:
    print("distributed-cache interactive shell. Commands: get/set/delete/status/which-nodes/exit")
    while True:
        try:
            line = input("cache> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not line:
            continue
        parts = line.split()
        verb, rest = parts[0].lower(), parts[1:]

        if verb in ("exit", "quit"):
            break
        elif verb == "get" and len(rest) == 1:
            cmd_get(cache, argparse.Namespace(key=rest[0]))
        elif verb == "set" and len(rest) >= 2:
            cmd_set(cache, argparse.Namespace(key=rest[0], value=" ".join(rest[1:]), ex=None))
        elif verb == "delete" and len(rest) == 1:
            cmd_delete(cache, argparse.Namespace(key=rest[0]))
        elif verb == "status":
            cmd_status(cache, None)
        elif verb == "which-nodes" and len(rest) == 1:
            cmd_which_nodes(cache, argparse.Namespace(key=rest[0]))
        else:
            print("usage: get <key> | set <key> <value> | delete <key> | status | which-nodes <key> | exit")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="cli.py", description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--health-checks", action="store_true",
        help="enable background health checking (see src/health.py)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_get = sub.add_parser("get", help="read a key")
    p_get.add_argument("key")
    p_get.set_defaults(func=cmd_get)

    p_set = sub.add_parser("set", help="write a key")
    p_set.add_argument("key")
    p_set.add_argument("value")
    p_set.add_argument("--ex", type=int, default=None, help="expiry in seconds")
    p_set.set_defaults(func=cmd_set)

    p_del = sub.add_parser("delete", help="delete a key")
    p_del.add_argument("key")
    p_del.set_defaults(func=cmd_delete)

    p_status = sub.add_parser("status", help="ping every node")
    p_status.set_defaults(func=cmd_status)

    p_which = sub.add_parser("which-nodes", help="show which nodes own a key")
    p_which.add_argument("key")
    p_which.set_defaults(func=cmd_which_nodes)

    p_repl = sub.add_parser("repl", help="interactive shell")
    p_repl.set_defaults(func=cmd_repl)

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    cache = ClusterClient(enable_health_checks=args.health_checks)
    try:
        return args.func(cache, args)
    finally:
        cache.close()


if __name__ == "__main__":
    sys.exit(main())
