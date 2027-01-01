#!/usr/bin/env python3
# Copyright (C) 2026  Arco Unbound contributors — AGPL-3.0, see LICENSE.
"""updatepkg.py -- the update package from a USB stick: manifest, versions, plan and install steps.

Reads the package (UNBOUND-UPDATE/manifest.json on the stick) and the installed versions, shows the state of every
component (up to date / update / downgrade / not installed), works out the install PLAN (dependencies and order)
and runs it. One source for the panel (update.py, page `update`) and the command line:

  python3 -m arcoscreen.updatepkg status [--package DIR]            # state per component
  python3 -m arcoscreen.updatepkg plan --select all [--package DIR] # dry-run plan
  python3 -m arcoscreen.updatepkg plan --select ams,display
  python3 -m arcoscreen.updatepkg --selftest                         # offline logic test (no hardware)

--package points at the folder with manifest.json; without it the usual mount points are scanned.
--mock installed.json  overrides the installed versions (tests without a printer).
"""
import argparse
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request

# the repo this package lives in (~/arco-unbound)
UNBOUND_REPO = os.environ.get("UNBOUND_REPO", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DISPLAY_MARKER = os.path.expanduser("~/.config/arcoscreen/display.version")
MOONRAKER = "http://127.0.0.1:7125/printer/objects/query?arco_ams"
PKG_SUBDIR = "UNBOUND-UPDATE"
ORDER_DEFAULT = {"unbound": 1, "display": 2, "ams": 3}
KIND = {"unbound": "semver", "display": "semver", "ams": "int"}

STATUS_UPTODATE, STATUS_UPDATE, STATUS_DOWNGRADE, STATUS_NEW, STATUS_UNKNOWN = \
    "aktuell", "update", "downgrade", "nicht installiert", "unbekannt"
# Same version number, another commit (a package rebuilt under the same number): offered, never ticked by itself.
STATUS_OTHER_BUILD = "anderer Stand"
# The kit's after-update failed on its current commit (2026-11-30): the same number and commit, but not done. Offered
# and ticked like an update, so the same package run again repeats the after-update (the installer's "already
# installed" way).
STATUS_UNFINISHED = "nicht abgeschlossen"
# The kit's installed commit travels in the installed-versions dict under this key (not a component of its own).
COMMIT_KEY = "unbound_commit"
# ... and under this one the commit named by the installer's after-update marker (None without a readable one).
AFTER_KEY = "unbound_after_pending"
# The marker scripts/unbound-install.sh writes beside the kit (AFTER_PENDING there) once the kit's files are the
# package's, and removes only after the after-update returned 0 (2026-11-30).
AFTER_PENDING_NAME = os.path.join(".arco-unbound", "kit-after-update-pending")
AFTER_PENDING_MAX = 4096                   # bytes read of it: two short lines are expected
COMMIT_SHORT = 7                           # hex digits shown, and the fewest a manifest's commit may have


# ---------- Versionen normalisieren / vergleichen ----------

def parse_ver(kind, raw):
    """Rohwert -> vergleichbarer Wert (tuple fuer semver, int fuer ams) oder None."""
    if raw is None:
        return None
    s = str(raw)
    if kind == "int":
        m = re.search(r"(\d{3,})", s)              # 'V-H18-I18-F25328' -> 25328 ; '25400' -> 25400
        return int(m.group(1)) if m else None
    m = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", s)   # '1.4.0' / 'v0.13.0-786-g..' -> (0,13,0)
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0))


def ver_str(kind, v):
    if v is None:
        return "-"
    return str(v) if kind == "int" else ".".join(map(str, v))


def disp_ver(cid, raw):
    """Installierte Version normalisiert anzeigen (AMS -> 25328, semver -> 1.3.0)."""
    k = KIND.get(cid, "semver")
    v = parse_ver(k, raw)
    return ver_str(k, v) if v is not None else "-"


def cmp_ver(a, b):
    if a == b:
        return 0
    return -1 if a < b else 1


def satisfies(kind, have, constraint):
    """have erfuellt z.B. '>=1.4.0' ? have/constraint sind Rohwerte."""
    m = re.match(r"\s*(>=|<=|==|>|<)?\s*(.+)\s*$", constraint)
    op, want_raw = (m.group(1) or ">="), m.group(2)
    h, w = parse_ver(kind, have), parse_ver(kind, want_raw)
    if h is None or w is None:
        return False
    c = cmp_ver(h, w)
    return {">=": c >= 0, "<=": c <= 0, "==": c == 0, ">": c > 0, "<": c < 0}[op]


# ---------- installierte Versionen erkennen (read-only) ----------

def kit_version():
    """the kit's VERSION file as it is on the disk now, None without one"""
    try:
        with open(os.path.join(UNBOUND_REPO, "VERSION")) as f:
            return f.read().strip() or None
    except OSError:
        return None


def detect_unbound():
    """the kit's own VERSION file (moves with every update, also from a stick); git describe only without one"""
    try:
        with open(os.path.join(UNBOUND_REPO, "VERSION")) as f:
            v = f.read().strip()
        if v:
            return v
    except OSError:
        pass
    try:
        out = subprocess.check_output(["git", "-C", UNBOUND_REPO, "describe", "--tags", "--always"],
                                      stderr=subprocess.DEVNULL, text=True).strip()
        return out or None
    except Exception:
        return None


def norm_commit(raw):
    """a commit hash as lower-case hex, None for anything else (missing, too short, not hex)"""
    s = str(raw or "").strip().lower()
    return s if re.fullmatch(r"[0-9a-f]{%d,64}" % COMMIT_SHORT, s) else None


def same_commit(a, b):
    """True/False when both are hashes (a shortened one matches as a prefix), None when either is unknown"""
    a, b = norm_commit(a), norm_commit(b)
    if a is None or b is None:
        return None
    return a.startswith(b) or b.startswith(a)


def short_commit(raw):
    c = norm_commit(raw)
    return c[:COMMIT_SHORT] if c else None


def detect_unbound_commit():
    """the kit clone's HEAD, read locally (no network); None when git or the clone is not there"""
    try:
        out = subprocess.check_output(["git", "-C", UNBOUND_REPO, "rev-parse", "HEAD"],
                                      stderr=subprocess.DEVNULL, text=True, timeout=20).strip()
    except Exception:
        return None
    return norm_commit(out)


def after_pending_path():
    """the installer's marker: the folder .arco-unbound beside the kit folder (read at call time, so a moved
    UNBOUND_REPO moves it too)"""
    return os.path.join(os.path.dirname(os.path.abspath(UNBOUND_REPO)), AFTER_PENDING_NAME)


def detect_after_pending():
    """the commit whose after-update has not finished (the marker's `commit=` line), None for a missing or
    unreadable marker -- that must never make a done kit look unfinished, nor the other way round (2026-11-30)"""
    try:
        with open(after_pending_path(), "rb") as f:
            text = f.read(AFTER_PENDING_MAX).decode("utf-8", "replace")
    except OSError:
        return None
    for line in text.splitlines():
        key, sep, val = line.partition("=")
        if sep and key.strip() == "commit":
            return norm_commit(val)
    return None


def after_pending(installed):
    """True when the marker names the kit's current HEAD; a marker for another commit is stale (a later update
    moved the kit on, or the clone was reset by hand) and is ignored, as is an unknown HEAD"""
    installed = installed or {}
    return same_commit(installed.get(AFTER_KEY), installed.get(COMMIT_KEY)) is True


def detect_display():
    try:
        with open(DISPLAY_MARKER) as f:
            return f.read().strip() or None
    except Exception:
        return None


def detect_ams():
    try:
        with urllib.request.urlopen(MOONRAKER, timeout=5) as r:
            d = json.load(r)
        return d["result"]["status"]["arco_ams"]["version"]
    except Exception:
        return None


DETECT = {"unbound": detect_unbound, "display": detect_display, "ams": detect_ams}


def installed_versions(mock=None):
    """{component id: raw version} plus COMMIT_KEY (the kit's commit, None when unknown) and AFTER_KEY (the commit of
    a pending after-update, None without); a mock may carry both too"""
    if mock:
        return dict(mock)
    got = {cid: DETECT[cid]() for cid in DETECT}
    got[COMMIT_KEY] = detect_unbound_commit()
    got[AFTER_KEY] = detect_after_pending()
    return got


# ---------- Paket / Manifest ----------

# where the stick's automount puts it (system/arco-usb-mount): arcoscreen's own list looks there as well
GCODES_USB = os.path.expanduser("~/printer_data/gcodes/USB*")


def looks_like_package(path):
    """a manifest.json outside UNBOUND-UPDATE/ counts only when it reads as an update package with a component
    this kit knows (any other program's manifest.json on the stick is not one)"""
    try:
        _, comps = read_manifest(path)
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return any(cid in KIND for cid in comps)


def package_in(root):
    """manifest.json of the update package on one stick (root), None without: UNBOUND-UPDATE/ as the release has
    it first, then the stick's top folder and one folder deeper -- a package copied without its folder, or a zip
    unpacked into a folder of its own (audit 2026-11-26: the panel then offered only the .tft beside it)"""
    pats = (os.path.join(root, PKG_SUBDIR, "manifest.json"), os.path.join(root, "manifest.json"),
            os.path.join(root, "*", "manifest.json"), os.path.join(root, "*", PKG_SUBDIR, "manifest.json"))
    for n, pat in enumerate(pats):
        for p in sorted(glob.glob(pat)):
            if os.path.isfile(p) and (n == 0 or looks_like_package(p)):
                return p
    return None


def find_package(explicit=None):
    if explicit:
        p = os.path.join(explicit, "manifest.json")
        return p if os.path.isfile(p) else (explicit if explicit.endswith(".json") else None)
    roots = [GCODES_USB, "/media/*/*", "/media/*", "/mnt/*", "/run/media/*/*"]
    for pat in roots:
        for d in sorted(glob.glob(pat)):
            p = package_in(d) if os.path.isdir(d) else None
            if p:
                return p
    return None


# a component's checksums (2026-11-27): "sha256" for its "file", "install_sha256" for its installer script; both
# optional, so packages built without them install as before. They catch a damaged stick or a copy that stopped
# half-way, not a deliberate change (the manifest beside the files would be changed with them).
CHECKSUM_KEYS = ("sha256", "install_sha256")
INSTALL_DEFAULT = "unbound-install.sh"


def _need(ok, what, c):
    if not ok:
        raise ValueError("Manifest: %s: %r" % (what, c))


def read_manifest(path):
    """(manifest, {id: component}); ValueError for a manifest whose fields have the wrong type -- a list where a
    text belongs crashed the page later, outside every check (audit 2026-11-26)"""
    with open(path) as f:
        m = json.load(f)
    _need(isinstance(m, dict), "kein Objekt", m)
    _need(isinstance(m.get("components", []), list), "'components' ist keine Liste", m.get("components"))
    comps = {}
    for c in m.get("components", []):
        _need(isinstance(c, dict), "Komponente ist kein Objekt", c)
        for k in ("id", "name", "version", "file"):
            if k not in c:
                raise ValueError("Manifest-Komponente ohne '%s': %r" % (k, c))
        if isinstance(c["version"], int) and not isinstance(c["version"], bool):
            c["version"] = str(c["version"])               # an AMS build number written as a number
        for k in ("id", "name", "version", "file"):
            _need(isinstance(c[k], str) and c[k].strip(), "'%s' ist kein Text" % k, c)
        for k in ("install", "commit"):
            _need(c.get(k) is None or isinstance(c[k], str), "'%s' ist kein Text" % k, c)
        c.setdefault("order", ORDER_DEFAULT.get(c["id"], 99))
        c.setdefault("requires", {})
        c.setdefault("reboot", c["id"] == "unbound")
        _need(isinstance(c["order"], int) and not isinstance(c["order"], bool), "'order' ist keine Zahl", c)
        _need(isinstance(c["requires"], dict) and all(isinstance(k, str) and isinstance(v, str)
                                                      for k, v in c["requires"].items()),
              "'requires' ist kein Objekt aus Texten", c)
        _need(isinstance(c["reboot"], bool), "'reboot' ist nicht true/false", c)
        for k in CHECKSUM_KEYS:
            if c.get(k) is None or c["file"].startswith("USER:"):
                c.pop(k, None)             # the owner's own file is checked against firmware/ams/known.json
                continue
            _need(isinstance(c[k], str) and re.fullmatch(r"[0-9A-Fa-f]{64}", c[k]),
                  "'%s' is not a SHA-256 checksum (64 hex digits)" % k, c)
            c[k] = c[k].lower()
        comps[c["id"]] = c
    return m, comps


def component_status(cid, installed_raw, avail_raw, installed_commit=None, avail_commit=None, unfinished=False):
    """the state of one component; with both commits known, the same number on another commit is
    STATUS_OTHER_BUILD (without either commit the number alone decides, as for packages without the field).
    unfinished: the installed one's own steps did not all finish (the kit's after-update marker for its HEAD), so
    what would be up to date is STATUS_UNFINISHED; every other state stays, as installing it finishes them too"""
    kind = KIND.get(cid, "semver")
    inst, av = parse_ver(kind, installed_raw), parse_ver(kind, avail_raw)
    if inst is None:
        return STATUS_NEW if av is not None else STATUS_UNKNOWN
    if av is None:
        return STATUS_UNKNOWN
    c = cmp_ver(inst, av)
    if c == 0:
        if same_commit(installed_commit, avail_commit) is False:
            return STATUS_OTHER_BUILD
        return STATUS_UNFINISHED if unfinished else STATUS_UPTODATE
    return STATUS_UPDATE if c < 0 else STATUS_DOWNGRADE


def commits(cid, comp, installed):
    """(installed commit, package commit) of a component: only the kit carries them"""
    if cid != "unbound":
        return None, None
    return (installed or {}).get(COMMIT_KEY), comp.get("commit")


def comp_status(cid, comp, installed):
    """component_status for a manifest component against the installed-versions dict (commit and the kit's
    after-update marker included)"""
    return component_status(cid, (installed or {}).get(cid), comp["version"], *commits(cid, comp, installed),
                            unfinished=(cid == "unbound" and after_pending(installed)))


def ver_labels(cid, comp, installed, status=None):
    """(installed, package) as shown: the numbers, and for another build of the same number the short commits too"""
    inst = disp_ver(cid, (installed or {}).get(cid))
    avail = comp["version"]
    if (status or comp_status(cid, comp, installed)) == STATUS_OTHER_BUILD:
        have, want = commits(cid, comp, installed)
        inst, avail = "%s (%s)" % (inst, short_commit(have)), "%s (%s)" % (avail, short_commit(want))
    return inst, avail


# ---------- Plan ----------

class PlanBlocked(ValueError):
    """Eine Voraussetzung ist weder installiert noch im Paket erfuellbar (cid braucht dep constraint)."""

    def __init__(self, cid, dep, constraint, text):
        ValueError.__init__(self, text)
        self.cid, self.dep, self.constraint = cid, dep, constraint


def build_plan(comps, installed, selected):
    """Gibt (ordered_ids, warnings) oder wirft bei harten Konflikten ValueError."""
    sel = set(comps) if selected == ["all"] else set(selected)
    unknown = sel - set(comps)
    if unknown:
        raise ValueError("Unbekannte Komponente(n): %s" % ", ".join(sorted(unknown)))
    warnings = []

    def eff(cid):   # Version, die nach dem Plan wirksam ist
        return comps[cid]["version"] if cid in sel else installed.get(cid)

    changed = True
    while changed:
        changed = False
        for cid in list(sel):
            for dep, constr in comps[cid].get("requires", {}).items():
                if satisfies(KIND.get(dep, "semver"), eff(dep), constr):
                    continue
                if dep in comps and satisfies(KIND.get(dep, "semver"), comps[dep]["version"], constr):
                    sel.add(dep); warnings.append("%s erfordert %s %s -> %s mitinstalliert"
                                                   % (cid, dep, constr, dep)); changed = True
                else:
                    raise PlanBlocked(cid, dep, constr,
                                      "%s braucht %s %s, aber weder installiert noch im Paket erfuellbar "
                                      "(installiert=%s, Paket=%s)."
                                      % (cid, dep, constr, installed.get(dep),
                                         comps[dep]["version"] if dep in comps else "—"))
    ordered = sorted(sel, key=lambda c: comps[c]["order"])
    return ordered, warnings


# ---------- Ausgabe / CLI ----------

def load_mock(args):
    """the installed versions a dry run pretends (--mock <json>), None without"""
    if not getattr(args, "mock", None):
        return None
    with open(args.mock) as f:
        return json.load(f)


def load_ctx(args):
    pkg = find_package(args.package)
    if not pkg:
        sys.exit("Kein Update-Paket gefunden (UNBOUND-UPDATE/manifest.json). --package angeben?")
    manifest, comps = read_manifest(pkg)
    mock = load_mock(args)
    installed = installed_versions(mock)
    return pkg, manifest, comps, installed


def status_rows(comps, installed):
    rows = []
    for cid in sorted(comps, key=lambda c: comps[c]["order"]):
        c = comps[cid]
        st = comp_status(cid, c, installed)
        inst, avail = ver_labels(cid, c, installed, st)
        # STATUS_OTHER_BUILD is offered but not ticked: it may be older or newer than what is installed.
        # STATUS_UNFINISHED is ticked: running the same package again is what finishes it (2026-11-30).
        rows.append({"id": cid, "name": c["name"], "installed": inst,
                     "available": avail, "status": st,
                     "default": st in (STATUS_UPDATE, STATUS_NEW, STATUS_UNFINISHED),
                     "needs_user_file": str(c["file"]).startswith("USER:")})
    return rows


def cmd_status(args):
    pkg, manifest, comps, installed = load_ctx(args)
    if getattr(args, "json", False):
        print(json.dumps({"package": manifest.get("package"), "components": status_rows(comps, installed)},
                         ensure_ascii=False))
        return
    print("Paket:", manifest.get("package", "?"), "(", pkg, ")")
    print("%-16s %-14s %-14s %s" % ("Komponente", "installiert", "verfuegbar", "Status"))
    for cid in sorted(comps, key=lambda c: comps[c]["order"]):
        c = comps[cid]
        st = comp_status(cid, c, installed)
        inst, avail = ver_labels(cid, c, installed, st)
        print("%-16s %-12s %-12s %s" % (c["name"], inst, avail, st))


def cmd_plan(args):
    pkg, manifest, comps, installed = load_ctx(args)
    sel = ["all"] if args.select == "all" else [s.strip() for s in args.select.split(",") if s.strip()]
    use_json = getattr(args, "json", False)
    try:
        ordered, warnings = build_plan(comps, installed, sel)
    except ValueError as e:
        if use_json:
            print(json.dumps({"blocked": str(e)}, ensure_ascii=False)); return
        sys.exit("PLAN BLOCKIERT: %s" % e)
    if use_json:
        steps = [{"id": cid, "name": comps[cid]["name"], "installed": ver_labels(cid, comps[cid], installed)[0],
                  "available": ver_labels(cid, comps[cid], installed)[1],
                  "status": comp_status(cid, comps[cid], installed),
                  "reboot": bool(comps[cid].get("reboot")),
                  "needs_user_file": str(comps[cid]["file"]).startswith("USER:")} for cid in ordered]
        print(json.dumps({"ordered": steps, "warnings": warnings}, ensure_ascii=False)); return
    for w in warnings:
        print("  Hinweis:", w)
    print("Sequenzieller Plan (eine Komponente nach der anderen):")
    for i, cid in enumerate(ordered, 1):
        c = comps[cid]
        st = comp_status(cid, c, installed)
        inst, avail = ver_labels(cid, c, installed, st)
        rb = "  + Reboot (Phase 2 danach)" if c.get("reboot") else ""
        src = "  [Nutzer-Datei noetig]" if str(c["file"]).startswith("USER:") else ""
        print("  %d. %-16s %s -> %s  (%s)%s%s"
              % (i, c["name"], inst, avail, st, rb, src))
    print("DRY-RUN -- es wurde nichts geflasht.")


# ---------- Flash-/Install-Schritte ----------

PENDING = os.path.expanduser("~/.config/unbound-updater/pending.json")
# The AMS step runs the kit's own updater (scripts/ams-update.py) from the root-owned, read-only copy that
# optimize-boot.sh installs, and only when that copy is unchanged (AMS_UPDATER_SHA256; the tests keep the value in
# step with the script). The firmware file is the user's own and must be listed in firmware/ams/known.json. While
# it runs, arco_ams has handed over the AMS port (ARCO_AMS_PORT). An update that did not finish is remembered
# (AMS_PENDING, with a copy of the firmware) and offered again on the display.
AMS_UPDATER = os.environ.get("AMS_UPDATER", "/usr/local/lib/arco-unbound/ams-update.py")
AMS_UPDATER_SHA256 = "e6bca98699b4df2ad8d2dd4cbc5beaa172bbc6bd5f0adbc9492a4b4931c08275"
AMS_UNTOUCHED = 3                          # the updater's exit status: refused, nothing sent but the version query
AMS_KNOWN = os.path.join(UNBOUND_REPO, "firmware", "ams", "known.json")
AMS_STATE_DIR = os.path.expanduser("~/.config/unbound-updater")
AMS_PENDING = os.path.join(AMS_STATE_DIR, "ams-update.json")
AMS_COPY = os.path.join(AMS_STATE_DIR, "ams-firmware.bin")
GCODE_SCRIPT = "http://127.0.0.1:7125/printer/gcode/script"
AMS_RELEASE = "ARCO_AMS_PORT RELEASE=1 TIMEOUT=900"
AMS_TAKE_BACK = "ARCO_AMS_PORT RELEASE=0"
AMS_BACK_WAIT = 30                         # s for arco_ams to reopen the port and read the version again
ARCOSCREEN_SVC = "arcoscreen"              # user-systemd-Dienst


def _run(cmd, dry):
    print("     $ " + " ".join(cmd))
    return 0 if dry else subprocess.call(cmd)


def user_file(c, pkgdir):
    """'USER:FW_Arco-AMS_*.bin' -> tatsaechliche Datei im Paketordner (oder None). With several files the one
    firmware/ams/known.json lists (a checked one), else the first by name -- the check then names it"""
    pat = c["file"][5:] if str(c["file"]).startswith("USER:") else c["file"]
    hits = sorted(h for h in glob.glob(os.path.join(pkgdir, pat)) if os.path.isfile(h))
    if len(hits) > 1:
        for h in hits:
            try:
                if known_ams(file_sha256(h)):
                    return h
            except OSError:
                continue
    return hits[0] if hits else None


# why the last host step failed: the installer's own "ERROR:" line, without its prefix (None when it gave none)
host_error = None
HOST_ERROR_MARK = "[unbound-install] ERROR: "
# Since 2026-11-27 the line starts with a keyword ([older], [branch], ... see scripts/unbound-install.sh) that the
# display turns into a sentence in the owner's language; an installer of an older package sends none.
HOST_ERROR_KW = re.compile(r"^\[([a-z]+)\]\s*")
# The installer's own work is seconds to a few minutes (a bundle of tens of MB verified and fetched on the eMMC, then
# the after-update); 30 minutes leave a wide margin for a slow stick and a busy system while the update page, which
# has no buttons while it runs, can never wait for good (S13, 2026-11-27). A stopped installer leaves the marker of
# its clone repair, so its next run repairs a kit it cut off half-way.
INSTALL_TIMEOUT = 1800
TIMEOUT_KW = "timeout"


def host_error_parts(line):
    """the installer's error line -> (keyword or None, the English reason)"""
    m = HOST_ERROR_KW.match(line or "")
    if not m:
        return None, line
    return m.group(1), line[m.end():]


def _stop_group(p):
    """the installer and everything it started (git, the after-update): one process group of its own"""
    import signal
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except (OSError, AttributeError):
        p.kill()


def install_unbound(c, pkgdir, dry, timeout=None):
    # Host update offline: the package brings the release's own installer (manifest field 'install', default
    # unbound-install.sh = scripts/unbound-install.sh of that release) and the kit as a git bundle (c['file']).
    # It fast-forwards the kit clone from the bundle and runs the after-update steps; the restart the panel asks
    # for afterwards puts it to work (guards, Klipper extras, arcoscreen). See scripts/unbound-install.sh.
    # Every refusal of the installer names its reason on stderr, after a keyword; that line is kept in host_error
    # for the panel, and passed on to stderr as before. An installer that runs longer than INSTALL_TIMEOUT is
    # stopped with its whole process group (a killed bash alone left git holding the pipe open) and reported as
    # "[timeout]".
    global host_error
    host_error = None
    script = os.path.join(pkgdir, c.get("install") or INSTALL_DEFAULT)
    f = os.path.join(pkgdir, c["file"])
    if not dry and not os.path.isfile(script):
        print("     Installer fehlt im Paket: %s" % script)
        return 1
    cmd = ["env", "ARCO_KIT=" + UNBOUND_REPO, "bash", script, f]
    if dry:
        return _run(cmd, dry)
    print("     $ " + " ".join(cmd))
    sys.stdout.flush()
    limit = INSTALL_TIMEOUT if timeout is None else timeout
    try:
        p = subprocess.Popen(cmd, stderr=subprocess.PIPE, text=True, errors="replace",
                             start_new_session=(os.name == "posix"))
    except OSError as e:
        host_error = str(e)
        return 1
    try:
        _, err = p.communicate(timeout=limit)
    except subprocess.TimeoutExpired:
        _stop_group(p)
        try:
            _, err = p.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            err = ""
        sys.stderr.write(err or "")
        host_error = "[%s] the installer did not finish within %d s and was stopped" % (TIMEOUT_KW, limit)
        sys.stderr.write(HOST_ERROR_MARK + host_error + "\n")
        return 124
    err = err or ""
    sys.stderr.write(err)
    if p.returncode != 0:
        for line in reversed(err.splitlines()):
            if line.startswith(HOST_ERROR_MARK):
                host_error = line[len(HOST_ERROR_MARK):].strip() or None
                break
    return p.returncode


def install_display(c, pkgdir, dry):
    tft = os.path.join(pkgdir, c["file"])
    rc = _run(["systemctl", "--user", "stop", ARCOSCREEN_SVC], dry)
    # Upload at 115200: 921600 froze the host on the test printer. Through the kit's own flasher
    # (arcoscreen.flashcli: panel lock, flash state for arcoscreen).
    # --kit: the package's .tft is the kit's display firmware -- state `done`, not `foreign` (which would make
    # arcoscreen leave the display alone from then on)
    cmd = ["env", "PYTHONPATH=" + UNBOUND_REPO, "python3", "-m", "arcoscreen.flashcli", "--baud", "115200",
           "--kit", tft]
    rc |= _run(cmd, dry)
    if not dry and rc == 0:
        write_display_marker(c["version"])
        print("     (Display-Marker geschrieben: %s = %s)" % (DISPLAY_MARKER, c["version"]))
    rc |= _run(["systemctl", "--user", "start", ARCOSCREEN_SVC], dry)
    return rc


def write_display_marker(version):
    """Die installierte Display-Version merken (das Panel selbst gibt sie nicht her)."""
    os.makedirs(os.path.dirname(DISPLAY_MARKER), exist_ok=True)
    with open(DISPLAY_MARKER, "w") as fh:
        fh.write(str(version))


def gcode(script, timeout=15):
    """one G-code line through Moonraker; True when Klipper took it"""
    req = urllib.request.Request(GCODE_SCRIPT, data=json.dumps({"script": script}).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r).get("result") == "ok"
    except Exception as e:                 # noqa: BLE001 -- Klipper down, command refused: the caller decides
        print("     G-Code '%s' nicht ausgefuehrt: %s" % (script, e))
        return False


def wait_ams_back(timeout=AMS_BACK_WAIT, sleep=None):
    """after the take-back: arco_ams reopens the port and reads the version again (it forgets it on close);
    the version it reports, None when it does not come back"""
    import time
    sleep = sleep or time.sleep
    for _ in range(int(timeout)):
        got = detect_ams()
        if got:
            return got
        sleep(1)
    return None


def ams_live():
    """what arco_ams knows about the first AMS unit: {'port': ..., 'version': ...}; {} without Klipper"""
    try:
        with urllib.request.urlopen(MOONRAKER, timeout=5) as r:
            st = json.load(r)["result"]["status"]["arco_ams"]
        return {"port": st.get("port"), "version": st.get("version")}
    except Exception:
        return {}


def ams_identity(version_text):
    """'V-H18-I18-F25328' -> (18, 18); None without a version line"""
    m = re.search(r"V-H(\d+)-I(\d+)-F\d+", version_text or "")
    return (int(m.group(1)), int(m.group(2))) if m else None


def stable_port(path):
    """/dev/ttyACM1 -> its /dev/serial/by-id/... name, which names exactly this unit and survives its restart"""
    if path and path.startswith("/dev/") and not path.startswith("/dev/serial/by-id/"):
        real = os.path.realpath(path)
        for p in sorted(glob.glob("/dev/serial/by-id/*")):
            if os.path.realpath(p) == real:
                return p
    return path


def file_sha256(path, text=False):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        if text:                           # a script: the same checksum whatever line endings a checkout made
            h.update(f.read().replace(b"\r\n", b"\n"))
        else:                              # in blocks: a bundle is tens of MB on a small board
            for block in iter(lambda: f.read(1 << 20), b""):
                h.update(block)
    return h.hexdigest()


def checked_files(c):
    """[(file name in the package, sha256)] the component's manifest entry carries a checksum for"""
    if str(c.get("file", "")).startswith("USER:"):
        return []
    out = []
    if c.get("sha256"):
        out.append((c["file"], str(c["sha256"]).lower()))
    if c.get("install_sha256"):
        out.append((c.get("install") or INSTALL_DEFAULT, str(c["install_sha256"]).lower()))
    return out


def bad_files(comps, pkgdir, ids=None):
    """[(component id, file name, 'missing' | 'mismatch')] for every file with a checksum in the manifest that is
    absent or differs, [] when all is well; ids limits it to those components (default: all). The raw bytes count:
    the package is copied as it was built, line endings included."""
    bad = []
    for cid in (list(comps) if ids is None else ids):
        for name, want in checked_files(comps.get(cid) or {}):
            try:
                got = file_sha256(os.path.join(pkgdir, name))
            except OSError:
                bad.append((cid, name, "missing"))
                continue
            if got != want:
                bad.append((cid, name, "mismatch"))
    return bad


def check_package_files(comps, pkgdir, ids):
    """before the first step, also in a dry run: stop with the damaged or missing file named, nothing installed"""
    if not any(checked_files(comps[cid]) for cid in ids if cid in comps):
        print("Note: the package lists no checksums, its files are not checked.")
        return
    bad = bad_files(comps, pkgdir, ids)
    if bad:
        what = {"missing": "missing", "mismatch": "damaged, checksum differs"}
        sys.exit("STOPPED, nothing installed: %s -- copy the package to the stick again."
                 % "; ".join("%s (%s): %s" % (name, cid, what[why]) for cid, name, why in bad))
    print("Checksums OK: %d file(s)." % sum(len(checked_files(comps[cid])) for cid in ids if cid in comps))


def known_ams(sha):
    """the firmware/ams/known.json entry with this checksum, None when the file is not a checked one"""
    try:
        with open(AMS_KNOWN) as f:
            entries = json.load(f).get("firmware", [])
    except (OSError, ValueError):
        return None
    for e in entries:
        if e.get("sha256") == sha:
            return e
    return None


AMS_WHY = {
    "tool": "AMS-Updater fehlt oder ist veraendert (%s) -- Drucker einmal aus- und einschalten" % AMS_UPDATER,
    "unknown": "unbekannte AMS-Firmware-Datei -- nur Dateien aus firmware/ams/known.json",
    "mismatch": "die Firmware-Datei passt nicht zur Version im Update-Paket",
    "model": "das angeschlossene AMS ist ein anderes Modell als die Firmware-Datei",
    "noams": "kein AMS verbunden oder nicht erkannt (arco_ams meldet keine Version)",
    "pending": "ein unterbrochenes AMS-Update wartet -- erst dieses wiederholen",
}


def entry_identity(entry):
    try:
        return int(entry["hw"]), int(entry["image"])
    except (KeyError, TypeError, ValueError):
        return None


def ams_check(binpath, version, resume=False):
    """before the AMS is touched: None when all is well, else a key of AMS_WHY. Checks the updater, the firmware
    file (checked list, version) and that the AMS connected is the model the file is for -- read from arco_ams,
    or for a resume from the marker, since an AMS waiting in its update mode reports nothing"""
    try:
        if file_sha256(AMS_UPDATER, text=True) != AMS_UPDATER_SHA256:
            return "tool"
    except OSError:
        return "tool"
    try:
        entry = known_ams(file_sha256(binpath))
    except OSError:
        return "unknown"
    if entry is None:
        return "unknown"
    if parse_ver("int", entry.get("version")) != parse_ver("int", version):
        return "mismatch"
    want = entry_identity(entry)
    if want is None:
        return "model"
    if resume:
        pend = ams_pending()
        if not pend or not pend.get("port"):
            return "noams"
        return None if tuple(pend.get("expect") or ()) == want else "model"
    live = ams_live()
    have = ams_identity(live.get("version"))
    if have is None or not live.get("port"):
        return "pending" if ams_pending() else "noams"
    return None if have == want else "model"


def ams_pending():
    """the AMS update that did not finish: {'version': ..., 'firmware': copy} or None"""
    try:
        with open(AMS_PENDING) as f:
            pend = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(pend, dict) or not os.path.isfile(pend.get("firmware", "")):
        return None
    return pend


def clear_ams_pending():
    for p in (AMS_PENDING, AMS_COPY):
        try:
            os.remove(p)
        except OSError:
            pass


def remember_ams(binpath, version, port, expect):
    """before the AMS is touched: keep a copy of the firmware and the marker (with the unit's stable port and its
    model) -- if power or cable go away in the middle, the AMS waits in its update mode and the display can
    repeat the update without the stick, on exactly this unit"""
    os.makedirs(AMS_STATE_DIR, exist_ok=True)
    # both on the disk before the update starts, like save_pending: a power cut is just what they are kept for
    # (rootfs commit=120), and a half-written marker or copy must never take the place of the old one
    if os.path.abspath(binpath) != os.path.abspath(AMS_COPY):
        shutil.copyfile(binpath, AMS_COPY + ".tmp")
        with open(AMS_COPY + ".tmp", "r+b") as f:
            os.fsync(f.fileno())
        os.replace(AMS_COPY + ".tmp", AMS_COPY)
    with open(AMS_PENDING + ".tmp", "w") as f:
        json.dump({"version": str(version), "firmware": AMS_COPY, "port": port, "expect": list(expect)}, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(AMS_PENDING + ".tmp", AMS_PENDING)


def run_ams_update(binpath, version, dry, resume=False):
    if dry:
        print("     G-Code: " + AMS_RELEASE)
        _run([sys.executable or "python3", AMS_UPDATER, "--flash", binpath, "<AMS-Port>", "--expect", "<Modell>"],
             dry)
        print("     G-Code: " + AMS_TAKE_BACK)
        return 0
    why = ams_check(binpath, version, resume)
    if why:
        print("     " + AMS_WHY[why])
        return 1
    expect = entry_identity(known_ams(file_sha256(binpath)))
    port = ams_pending()["port"] if resume else stable_port(ams_live()["port"])
    cmd = [sys.executable or "python3", AMS_UPDATER, "--flash", binpath, port, "--expect", "H%d-I%d" % expect]
    if resume:
        cmd.append("--resume")
    if not gcode(AMS_RELEASE):
        print("     arco_ams gibt den AMS-Port nicht frei (Druck laeuft? Klipper nicht bereit?)")
        return 1
    try:
        remember_ams(binpath, version, port, expect)
        rc = _run(cmd, dry)
    finally:
        if not gcode(AMS_TAKE_BACK):
            print("     Port nicht zurueckgeholt -- arco_ams holt ihn nach spaetestens 15 min selbst zurueck")
    if rc == AMS_UNTOUCHED and not resume:
        # The updater sent nothing but the version query (2026-12-14): the AMS runs its firmware as before, and the
        # marker written above would make the display say it waits in its update mode and ask on every start. Before
        # this run arco_ams read the AMS's version (ams_check), so an older marker was stale as well. A resume keeps
        # its marker: that AMS was waiting before this run.
        print("     the AMS updater refused before sending anything -- the AMS is unchanged")
        clear_ams_pending()
        return rc
    if rc != 0:
        return rc
    got = wait_ams_back()
    if not got:
        print("     AMS nach dem Update nicht wieder gemeldet")
        return 1
    if parse_ver("int", got) != parse_ver("int", version):
        print("     AMS meldet %s, erwartet %s -- Update wiederholen" % (got, version))
        return 1
    clear_ams_pending()
    return 0


def install_ams(c, pkgdir, dry):
    binpath = user_file(c, pkgdir)
    if binpath is None:
        print("     AMS-Firmware fehlt -- Nutzer muss '%s' in den Paketordner legen." % c["file"])
        if not dry:
            return 1
        binpath = "<deine_AMS.bin>"
    return run_ams_update(binpath, c["version"], dry)


def resume_ams(dry=False):
    """repeat an AMS update that did not finish, from the kept copy of the firmware"""
    pend = ams_pending()
    if pend is None:
        print("     kein unterbrochenes AMS-Update")
        return 1
    return run_ams_update(pend["firmware"], pend["version"], dry, resume=True)


def ams_pending_stale(pend=None):
    """True when the marker of an unfinished update no longer fits (2026-12-14): the AMS on the marker's port answers
    arco_ams with its firmware version, so it does not wait in its update mode -- an AMS in that mode reports none.
    Without Klipper, or with no version, nothing is known and the marker stays."""
    pend = pend if pend is not None else ams_pending()
    if not pend or not pend.get("port"):
        return False
    live = ams_live()
    if ams_identity(live.get("version")) is None or not live.get("port"):
        return False
    return stable_port(live["port"]) == pend["port"]


def ams_rescue_info(binpath):
    """(firmware/ams/known.json entry, None) for the owner's AMS firmware file, or (None, reason)"""
    try:
        entry = known_ams(file_sha256(binpath))
    except OSError as e:
        return None, "cannot read %s: %s" % (binpath, e)
    if entry is None:
        return None, "%s is not a checked AMS firmware (not in firmware/ams/known.json) -- nothing done" % binpath
    if entry_identity(entry) is None:
        return None, "firmware/ams/known.json names no model (hw / image) for this file -- nothing done"
    return entry, None


def rescue_ams(binpath, port, dry=False):
    """The AMS waits in its update mode and no marker says so (2026-12-14): a new image, a reset of the settings, or an
    update broken off under another system. arco_ams then sees no AMS, and the display offers nothing. The owner names
    the firmware file and the port (scripts/ams-menu.sh asks, with the model); this writes the marker for exactly that
    and repeats the update as a resume -- the same steps and checks as the display's repeat, which also takes over if
    this one breaks off. Refused when the AMS on that port answers with its firmware: it does not wait then."""
    entry, why = ams_rescue_info(binpath)
    if entry is None:
        print("     " + why)
        return 1
    expect = entry_identity(entry)
    port = stable_port(port)
    if ams_pending_stale({"port": port}):
        print("     the AMS on %s answers with its firmware version: it does not wait in its update mode."
              " Update it through the update package instead -- nothing done." % port)
        return 1
    if dry:
        return run_ams_update(binpath, entry.get("version"), True, resume=True)
    remember_ams(binpath, entry.get("version"), port, expect)
    return run_ams_update(AMS_COPY, entry.get("version"), False, resume=True)


def cmd_ams_rescue(args):
    entry, why = ams_rescue_info(args.firmware)
    if entry is None:
        print(why)
        sys.exit(1)
    if not args.yes:
        print("AMS firmware %s: version %s for the AMS model H%d-I%d (%s)"
              % (args.firmware, entry.get("version"), entry["hw"], entry["image"], entry.get("file", "?")))
        return
    if not args.port:
        sys.exit("--port is needed with --yes")
    refuse_while_printing()
    sys.exit(rescue_ams(args.firmware, args.port))


INSTALL = {"unbound": install_unbound, "display": install_display, "ams": install_ams}


def verify_component(cid, want_raw, want_commit=None):
    """after a step: the component reports the package's version -- and, when the package names the kit's commit,
    the kit stands on that commit (the same number alone does not tell another build of it apart)"""
    got = DETECT[cid]()
    k = KIND.get(cid, "semver")
    ok = got is not None and parse_ver(k, got) == parse_ver(k, want_raw)
    print("     Verify %s: installiert=%s erwartet=%s -> %s"
          % (cid, disp_ver(cid, got), ver_str(k, parse_ver(k, want_raw)), "OK" if ok else "ABWEICHUNG"))
    if ok and cid == "unbound" and norm_commit(want_commit):
        have = detect_unbound_commit()
        ok = same_commit(have, want_commit) is True
        print("     Verify %s commit: installiert=%s erwartet=%s -> %s"
              % (cid, short_commit(have) or "-", short_commit(want_commit), "OK" if ok else "ABWEICHUNG"))
    # the kit's after-update marker still naming HEAD: the files are the package's, its after-update is not done
    # (2026-11-30) -- the same rule the page's row follows, so a step cannot pass as done while the row says not
    if ok and cid == "unbound":
        pending = detect_after_pending()
        if pending and same_commit(pending, detect_unbound_commit()) is True:
            ok = False
            print("     Verify %s after-update: still pending for %s -> ABWEICHUNG" % (cid, short_commit(pending)))
    return ok


def want_commit(cid, comp):
    """the commit a step must reach (only the kit's, and only when the package names one)"""
    return norm_commit(comp.get("commit")) if cid == "unbound" else None


def save_pending(pkgdir, remaining, dry):
    if dry:
        print("     (Phase 2 wuerde gespeichert: %s -> %s)" % (PENDING, remaining))
        return
    os.makedirs(os.path.dirname(PENDING), exist_ok=True)
    with open(PENDING, "w") as f:
        json.dump({"package": pkgdir, "remaining": remaining}, f)
        f.flush()
        os.fsync(f.fileno())                 # a restart follows at once (rootfs commit=120)
    print("     Phase 2 gespeichert: %s" % PENDING)


def load_pending():
    """the steps saved for after the restart: {'package': dir, 'remaining': [ids]}, None without (or unreadable)"""
    try:
        with open(PENDING) as f:
            p = json.load(f)
        if isinstance(p.get("package"), str) and isinstance(p.get("remaining"), list):
            return p
    except (OSError, ValueError, AttributeError):
        pass
    return None


def clear_pending():
    try:
        os.remove(PENDING)
    except OSError:
        pass


def run_steps(comps, installed, pkgdir, ordered, dry):
    """Fuehrt die geordneten Schritte aus. Bei reboot-Komponente + Rest: persistieren + Phase-1-Ende."""
    remaining = list(ordered)
    while remaining:
        cid = remaining.pop(0)
        c = comps[cid]
        st = comp_status(cid, c, installed)
        inst, avail = ver_labels(cid, c, installed, st)
        print("--> %s  %s -> %s  (%s)" % (c["name"], inst, avail, st))
        rc = INSTALL[cid](c, pkgdir, dry)
        if rc != 0:
            sys.exit("ABBRUCH bei %s (rc=%d). Nichts Weiteres ausgefuehrt." % (c["name"], rc))
        wc = want_commit(cid, c)
        if not dry and not (verify_component(cid, c["version"], wc) if wc else verify_component(cid, c["version"])):
            sys.exit("ABBRUCH: %s nach Install nicht auf erwarteter Version." % c["name"])
        if c.get("reboot") and remaining:
            save_pending(pkgdir, remaining, dry)
            print("Phase 1 fertig. **Reboot noetig** -- danach:  python3 -m arcoscreen.updatepkg resume")
            if dry:
                print("   (Dry-run: zeige den Rest trotzdem)")
                continue
            return
    print("FERTIG.")


def print_state():
    """print_stats.state from Moonraker ('printing', 'paused', 'standby', ...), None when nobody answers"""
    url = os.environ.get("ARCO_MOONRAKER", "http://127.0.0.1:7125") + "/printer/objects/query?print_stats"
    try:
        with urllib.request.urlopen(url, timeout=4) as r:
            return json.load(r)["result"]["status"]["print_stats"]["state"]
    except Exception:
        return None


def refuse_while_printing():
    """apply/resume --yes over SSH (2026-12-14): only the host installer asked about a running print; the display
    flash (arcoscreen stopped, the panel taken) and the AMS step (its port taken from arco_ams) ran under one. Asked
    before the first step, as scripts/_print-guard.sh asks; no answer is no refusal -- nothing prints then. The
    display checks this itself before it calls the steps."""
    st = print_state()
    if st in ("printing", "paused"):
        sys.exit("[printing] this printer is %s right now; nothing changed -- run it again once the print has "
                 "finished" % st)


def cmd_apply(args):
    pkg, manifest, comps, installed = load_ctx(args)
    pkgdir = os.path.dirname(pkg)
    sel = ["all"] if args.select == "all" else [s.strip() for s in args.select.split(",") if s.strip()]
    try:
        ordered, warnings = build_plan(comps, installed, sel)
    except ValueError as e:
        sys.exit("PLAN BLOCKIERT: %s" % e)
    for w in warnings:
        print("Hinweis:", w)
    dry = not args.yes
    print("=== %s ===" % ("DRY-RUN (nichts wird geflasht; --yes fuer echt)" if dry else "ECHTES INSTALLIEREN"))
    check_package_files(comps, pkgdir, ordered)
    if not dry:
        refuse_while_printing()
    run_steps(comps, installed, pkgdir, ordered, dry)


def cmd_resume(args):
    if not os.path.isfile(PENDING):
        sys.exit("Keine Phase-2 vorhanden (%s fehlt)." % PENDING)
    with open(PENDING) as f:
        p = json.load(f)
    manifest, comps = read_manifest(os.path.join(p["package"], "manifest.json"))
    installed = installed_versions(load_mock(args))
    dry = not args.yes
    print("=== Phase 2 (resume) %s ===" % ("DRY-RUN" if dry else "ECHT"))
    check_package_files(comps, p["package"], [cid for cid in p["remaining"] if cid in comps])
    if not dry:
        refuse_while_printing()
    run_steps(comps, installed, p["package"], p["remaining"], dry)
    if not dry:
        os.remove(PENDING)


SAMPLE_MANIFEST = {"package": "test", "components": [
    {"id": "unbound", "name": "Unbound (Host)", "version": "1.4.0", "file": "u.tar.gz",
     "order": 1, "requires": {}},
    {"id": "display", "name": "Display", "version": "2.3.0", "file": "d.tft",
     "order": 2, "requires": {"unbound": ">=1.4.0"}},
    {"id": "ams", "name": "AMS", "version": "25400", "file": "USER:ams.bin",
     "order": 3, "requires": {"unbound": ">=1.3.0", "display": ">=2.0.0"}}]}


def selftest():
    ok = True
    _, comps = (SAMPLE_MANIFEST, {c["id"]: {**c} for c in SAMPLE_MANIFEST["components"]})
    for c in comps.values():
        c.setdefault("order", ORDER_DEFAULT.get(c["id"], 99))

    def check(name, cond):
        nonlocal ok
        ok &= cond
        print("  %-42s %s" % (name, "OK" if cond else "FAIL"))

    # Versionen/Status
    check("ams 'V-H18-I18-F25328' -> 25328", parse_ver("int", "V-H18-I18-F25328") == 25328)
    check("git-describe -> semver", parse_ver("semver", "v0.13.0-786-g461c4e37") == (0, 13, 0))
    check("status update (25328<25400)", component_status("ams", "V...F25328", "25400") == STATUS_UPDATE)
    check("status aktuell", component_status("display", "2.3.0", "2.3.0") == STATUS_UPTODATE)
    check("status downgrade", component_status("unbound", "1.5.0", "1.4.0") == STATUS_DOWNGRADE)
    check("status nicht installiert", component_status("ams", None, "25400") == STATUS_NEW)
    check("gleiche Nummer, gleicher Commit", component_status("unbound", "1.0.8", "1.0.8", "abcdef0123", "abcdef0")
          == STATUS_UPTODATE)
    check("gleiche Nummer, anderer Commit", component_status("unbound", "1.0.8", "1.0.8", "abcdef0123", "1234567")
          == STATUS_OTHER_BUILD)
    check("Commit fehlt -> nur die Nummer", component_status("unbound", "1.0.8", "1.0.8", None, "1234567")
          == STATUS_UPTODATE)
    check("satisfies >=1.4.0 (1.4.0)", satisfies("semver", "1.4.0", ">=1.4.0"))
    check("not satisfies >=2.0 (1.9)", not satisfies("semver", "1.9.0", ">=2.0.0"))
    # Plan: nur ams gewaehlt, display installiert 1.0 -> muss blocken (display<2.0 nicht erfuellbar? erfuellbar via Paket 2.3)
    inst = {"unbound": "1.4.0", "display": "1.0.0", "ams": "V...F25328"}
    ordered, warn = build_plan(comps, inst, ["ams"])
    check("Plan zieht display+unbound dazu", ordered == ["unbound", "display", "ams"] or ordered == ["display", "ams"])
    check("Reihenfolge sortiert nach order", ordered == sorted(ordered, key=lambda c: comps[c]["order"]))
    # harter Block: display braucht unbound>=1.4, installiert 1.2, Paket hat unbound 1.4 -> wird dazugezogen (kein Block)
    try:
        build_plan(comps, {"unbound": "1.2.0", "display": None, "ams": None}, ["display"])
        check("display ohne unbound -> zieht unbound dazu", True)
    except ValueError:
        check("display ohne unbound -> zieht unbound dazu", False)
    print("SELFTEST", "PASS" if ok else "FAIL")
    return ok


def main():
    ap = argparse.ArgumentParser(description="Unbound Updater (read-only Teil).")
    ap.add_argument("--selftest", action="store_true")
    sub = ap.add_subparsers(dest="cmd")
    for name in ("status", "plan", "apply"):
        p = sub.add_parser(name)
        p.add_argument("--package")
        p.add_argument("--mock")
        if name in ("plan", "apply"):
            p.add_argument("--select", required=True, help="all | id,id,...")
        if name in ("status", "plan"):
            p.add_argument("--json", action="store_true", help="maschinenlesbare Ausgabe (fuer die Display-UI)")
        if name == "apply":
            p.add_argument("--yes", action="store_true", help="wirklich flashen (sonst Dry-run)")
    pr = sub.add_parser("resume")
    pr.add_argument("--mock")
    pr.add_argument("--yes", action="store_true")
    # an AMS waiting in its update mode without a marker (scripts/ams-menu.sh, 2026-12-14): without --yes only the
    # file is checked and its model named
    pa = sub.add_parser("ams-rescue")
    pa.add_argument("--firmware", required=True)
    pa.add_argument("--port")
    pa.add_argument("--yes", action="store_true")
    a = ap.parse_args()
    if a.selftest or not a.cmd:
        sys.exit(0 if selftest() else 1)
    {"status": cmd_status, "plan": cmd_plan, "apply": cmd_apply, "resume": cmd_resume,
     "ams-rescue": cmd_ams_rescue}[a.cmd](a)


if __name__ == "__main__":
    main()
