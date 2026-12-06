#!/usr/bin/env python3
"""Scaffold a new meta driver (static discovery, one device) that already follows the ground rules.

The generated file uses only keys and command types documented in the references: static discover,
template with dynamicname / stable dynamicid, version 1, and - when a state source is given - an mqtt
or polling http-get listener feeding labels through guarded, sanitized evalwrites, started once per
session by the ListenerOn guard (__LISTEN wired into every visible button). It then runs check_driver.py.

Examples
  python3 scripts/new_driver.py --name "Living TV" --manufacturer Acme --type TV --id AcmeTV01 \\
      --ip 192.168.1.60 --mac AA:BB:CC:DD:EE:FF \\
      --button "POWER ON=wol:$DeviceMAC" \\
      --button "VOLUME UP=http-get:http://$DeviceIP/api/key?k=volup" \\
      --mqtt-state acme/tv/state --label "STATUS=Status=status" \\
      -o Acme-TV.json

  Button spec : "NAME=type:command" (type is one of the command types, case-sensitive; the command is
                written as is, so quote it for your shell: $DeviceIP must reach the file literally).
  Label spec  : "KEY=Displayed text=jsonField" (KEY: letters and digits only; jsonField: a top-level
                field of the JSON state).
  --buttons-file: one button spec per line (# comments and blank lines ignored).
"""
import argparse
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from check_driver import TYPES, DEVICE_TYPES  # noqa: E402

NAME_RE = re.compile(r"^[A-Za-z0-9]+$")
FIELD_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
GUARD = {"test": "DYNAMIK !$ListenerOn", "then": "__LISTEN"}
SANITIZE = ('.replace(/[\\u0000-\\u001f\\u007f]/g, " ").replace(/\\\\/g, "/")'
            '.replace(/"/g, "\'").replace(/\\$/g, "\\uFF04")')


def fail(msg):
    sys.exit("new_driver: " + msg)


def parse_button(spec):
    if "=" not in spec:
        fail("button %r: expected NAME=type:command" % spec)
    name, rest = spec.split("=", 1)
    name = name.strip()
    if ":" not in rest:
        fail("button %r: expected NAME=type:command" % spec)
    ctype, command = rest.split(":", 1)
    ctype = ctype.strip()
    if ctype not in TYPES:
        hint = [t for t in TYPES if t.lower() == ctype.lower()]
        fail("button %r: unknown command type %r%s" % (name, ctype, " (did you mean %r?)" % hint[0] if hint else ""))
    if not re.match(r"^[A-Z0-9][A-Z0-9 _-]*$|^__[A-Z0-9_]+$", name):
        fail("button %r: use upper-case letters, digits and spaces (no '+' nor accents)" % name)
    return name, {"type": ctype, "command": command}


def parse_label(spec):
    parts = spec.split("=")
    if len(parts) != 3:
        fail("label %r: expected KEY=Displayed text=jsonField" % spec)
    key, text, field = (p.strip() for p in parts)
    if not NAME_RE.match(key):
        fail("label key %r: letters and digits only (the remote crashes at sync otherwise)" % key)
    if not FIELD_RE.match(field):
        fail("label %r: jsonField %r must be a plain identifier" % (key, field))
    return key, text, field


def label_value(field, var):
    # $Result is escaped by meta before evaluation; $var is re-read raw, which is safe because every value
    # written here is sanitized (no " nor \ nor $). Missing field or unreadable payload: keep the old value.
    return ('DYNAMIK let r = {}; if ("$Result" != "undefined") { try { r = JSON.parse("$Result"); } catch (e) {} } '
            'if (Array.isArray(r)) { r = r[0] || {}; } '
            'let t = (r && r.%s != null) ? String(r.%s)%s.trim() : null; '
            't === null ? "$%s" : (t ? t : " ");' % (field, field, SANITIZE, var))


def build(a):
    if a.type not in DEVICE_TYPES:
        fail("unknown NEEO type %r (valid: %s)" % (a.type, ", ".join(sorted(DEVICE_TYPES))))
    if not NAME_RE.match(a.id):
        fail("--id %r: letters and digits only, and stable (MAC or hardware id rather than a DHCP IP)" % a.id)

    specs = list(a.button or [])
    if a.buttons_file:
        with open(a.buttons_file, encoding="utf-8") as f:
            specs += [l.strip() for l in f if l.strip() and not l.lstrip().startswith("#")]
    buttons = {}
    for s in specs:
        n, b = parse_button(s)
        if n in buttons:
            fail("button %r defined twice" % n)
        buttons[n] = b
    if not buttons:
        fail("give at least one --button")

    labels = [parse_label(s) for s in (a.label or [])]
    source = a.mqtt_state or a.poll
    if labels and not source:
        fail("--label needs a state source: --mqtt-state TOPIC or --poll URL")
    if source and not labels:
        fail("a state source without --label shows nothing: add at least one --label")
    if a.mqtt_state and a.poll:
        fail("choose one state source: --mqtt-state or --poll")

    variables = {}
    if a.ip:
        variables["DeviceIP"] = a.ip
    if a.mac:
        variables["DeviceMAC"] = a.mac
    tpl = {
        "dynamicname": "DYNAMIK_INST_START %s DYNAMIK_INST_END" % a.name,
        "dynamicid": "DYNAMIK_INST_START %s DYNAMIK_INST_END" % a.id,
        "variables": variables,
    }

    if source:
        lab, evalwrites = {}, []
        for key, text, field in labels:
            var = key[0].upper() + key[1:].lower() + "Text"
            if var in variables:
                fail("two labels give the same variable %r" % var)
            variables[var] = " "
            lab[key] = {"label": text, "listen": var}
            evalwrites.append({"variable": var, "value": label_value(field, var)})
        variables["ListenerOn"] = False
        if a.mqtt_state:
            listener = {"type": "mqtt", "command": a.mqtt_state, "queryresult": "", "evalwrite": evalwrites}
        else:
            listener = {"type": "http-get", "command": a.poll, "pooltime": str(max(3000, a.pooltime)),
                        "poolduration": "", "queryresult": "$.", "evalwrite": evalwrites}
        tpl["labels"] = lab
        tpl["listeners"] = {"DeviceState": listener}
        for b in buttons.values():
            b["evaldo"] = [dict(GUARD)]
        buttons = dict({"__LISTEN": {"type": "static", "command": ".",
                                     "evalwrite": [{"variable": "ListenerOn", "value": True}],
                                     "evaldo": [{"test": True, "then": "__INITIALISE"}]}}, **buttons)

    names = sorted(variables)
    for x in names:
        for y in names:
            if x != y and y.startswith(x):
                fail("variable %r is a prefix of %r: rename one" % (x, y))
    tpl["buttons"] = buttons

    return {
        "name": a.name,
        "manufacturer": a.manufacturer,
        "type": a.type,
        "version": 1,
        "discover": {
            "welcomeheadertext": a.name,
            "welcomedescription": "powered by meta",
            "command": {"type": "static", "command": ".", "queryresult": "$.*"},
        },
        "template": tpl,
    }


def main(argv):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--name", required=True, help="device name shown in the NEEO app")
    p.add_argument("--manufacturer", required=True)
    p.add_argument("--type", required=True, help="NEEO device type, e.g. TV, AVRECEIVER, MEDIAPLAYER")
    p.add_argument("--id", required=True, help="stable dynamicid, letters and digits (MAC or hardware id)")
    p.add_argument("--ip", help="value of the DeviceIP variable")
    p.add_argument("--mac", help="value of the DeviceMAC variable (for wol)")
    p.add_argument("--button", action="append", help='"NAME=type:command", repeatable')
    p.add_argument("--buttons-file", help="file with one button spec per line")
    p.add_argument("--mqtt-state", metavar="TOPIC", help="retained JSON state topic (preferred over polling)")
    p.add_argument("--poll", metavar="URL", help="http-get URL returning JSON state (polled)")
    p.add_argument("--pooltime", type=int, default=3000, help="polling period in ms (minimum 3000)")
    p.add_argument("--label", action="append", help='"KEY=Displayed text=jsonField", repeatable')
    p.add_argument("-o", "--output", required=True)
    p.add_argument("--force", action="store_true", help="overwrite an existing file")
    a = p.parse_args(argv)
    if os.path.basename(a.output).endswith("-flow.json"):
        fail("a driver file never ends with -flow.json (that name is for Node-RED flows)")
    if os.path.exists(a.output) and not a.force:
        fail("%s exists: use --force, or edit it and bump its version instead" % a.output)

    d = build(a)
    with open(a.output, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)
        f.write("\n")
    print("written: %s" % a.output)
    r = subprocess.run([sys.executable, os.path.join(HERE, "check_driver.py"), a.output])
    if "listeners" in d["template"]:
        subprocess.run(["node", os.path.join(HERE, "simulate_guard.js"), a.output])
    return r.returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
