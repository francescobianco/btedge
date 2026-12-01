"""Entry point: btedge [--config FILE] [--fake] | btedge enroll TARGET | btedge bluetooth [MODE]
| btedge release|on|off|status (short for btedge bluetooth MODE)"""
import argparse
import logging
import os
import signal
import sys
import threading

from . import config, trust
from .actions import Dispatcher
from .automation import Automation
from .switch import MODE_FILE
from .profiler import Profiler
from .bluez import BluezBackend, FakeBackend
from .corebluetooth import CoreBluetoothBackend
from .mesh import Mesh
from .registry import Registry
from .web import Panel

log = logging.getLogger("btedge")

# btedge release|on|off|status = btedge bluetooth release|on|off|status
SHORTCUTS = ("release", "on", "off", "status")
COMMANDS = """commands:
  btedge release           leave the Bluetooth adapter to the host (powered, btedge hands off)
  btedge on                btedge takes the adapter back
  btedge off               switch the radio off
  btedge status            the node's Bluetooth mode
  btedge bluetooth [MODE]  the same, long form (btedge bluetooth --help)
  btedge enroll TARGET     admit a node into the mesh (btedge enroll --help)

With no command: run the node (as the service does). On Linux the Bluetooth commands
need the user of the service: the installed `btedge` asks sudo by itself."""


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["enroll"]:
        from .enroll import main as enroll
        return enroll(argv[1:])
    if argv[:1] == ["bluetooth"] or argv[:1] and argv[0] in SHORTCUTS:
        from .switch import main as switch
        return switch(argv[1:] if argv[0] == "bluetooth" else argv)
    parser = argparse.ArgumentParser(prog="btedge", description="Bluetooth edge mesh node",
                                     epilog=COMMANDS, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("-c", "--config", help="JSON config file (default: %s if present)" % config.DEFAULT_PATH)
    parser.add_argument("--fake", action="store_true", help="simulate Bluetooth devices")
    parser.add_argument("--port", type=int, help="override the HTTP port")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        cfg = config.load(args.config)
    except (ValueError, trust.TrustError) as exc:
        raise SystemExit("btedge: %s" % exc)
    if args.fake:
        cfg["scanner"]["backend"] = "fake"
    if args.port:
        cfg["http"]["port"] = args.port

    identity = trust.Identity(cfg["state_dir"], cfg["mesh"]["owner"], name=cfg["node_name"], role=cfg["role"])
    verifier = trust.Verifier(cfg["mesh"]["owner"])
    node = {"id": identity.node_id, "name": cfg["node_name"], "http": cfg["http"]["port"], "role": cfg["role"]}
    registry = Registry(node, device_ttl=cfg["scanner"]["device_ttl"],
                        node_ttl=cfg["mesh"]["node_ttl"], max_hops=cfg["mesh"]["max_hops"],
                        labels_path=os.path.join(cfg["state_dir"], "labels.json"),
                        shared_path=os.path.join(cfg["state_dir"], "shared.json"),
                        identity=identity, verifier=verifier)
    scanner = cfg["scanner"]
    if scanner["backend"] == "none":
        backend = None
    elif scanner["backend"] == "fake":
        backend = FakeBackend(registry, room=scanner["fake_room"], rooms=scanner["fake_rooms"],
                              radios=scanner["fake_radios"])
    elif scanner["backend"] == "corebluetooth":
        backend = CoreBluetoothBackend(registry)
    else:
        backend = BluezBackend(registry, node["id"], adapter=scanner["adapter"],
                               advertise=scanner["advertise"], cache_ttl=scanner["cache_ttl"],
                               rescan_interval=scanner["rescan_interval"],
                               keep_connected=scanner["keep_connected"])
    mesh = Mesh(registry, cfg["mesh"], identity, verifier)
    profiler = Profiler(os.path.join(cfg["state_dir"], "profiles.json"))
    dispatcher = Dispatcher(registry, backend, profiler, on_result=mesh.kick,
                            mode_file=os.path.join(cfg["state_dir"], MODE_FILE)) if backend else None
    automation = Automation(registry, {"connect": backend.connect, "disconnect": backend.disconnect,
                                       "action": dispatcher.run}, profiler) if backend else None
    panel = Panel(registry, mesh, backend, cfg["http"]["host"], cfg["http"]["port"], profiler=profiler,
                  admin_password=cfg["admin"]["password"], admin_user=cfg["admin"]["user"],
                  password_file=os.path.join(cfg["state_dir"], "admin_password.hash"),
                  join={"url": cfg["public_url"], "owner": cfg["mesh"]["owner"]} if cfg["role"] == "control" else None)

    if backend:
        backend.start()
        dispatcher.start()
        automation.start()
    mesh.start()
    panel.start()
    if cfg["role"] == "control":
        log.info("control node: panel user %r, password changed from the panel, else from config/env "
                 "or %s/admin_password", cfg["admin"]["user"], cfg["state_dir"])
    log.info("%s node %s (%s) panel on http://%s:%d", cfg["role"], node["name"], node["id"],
             cfg["http"]["host"], panel.port)

    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    stop.wait()
    mesh.stop()
    panel.stop()


if __name__ == "__main__":
    main()
