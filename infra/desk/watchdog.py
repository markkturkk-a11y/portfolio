"""DESK WATCHDOG (A3): supervisor for the "check once a month" mode.

What it does:
  1. Starts all desk bots itself (each in its own window) and watches them:
     process died OR heartbeat went stale -> restart (with backoff; >5
     restarts/hour -> CRITICAL alert and the bot is paused for an hour).
  2. RISK AUDIT every 10 min:
     - kill-switch: equity drawdown from peak >= 45% -> stops the bots, closes
       ALL positions, writes KILL_SWITCH.flag, CRITICAL alert. While the flag
       exists, the bots do not start.
     - naked spot (TAC bug class): a coin other than USDT/USDC worth >$500 without
       a perp hedge in state_neutral -> auto-sell + WARN alert.
     - naked short option: short option without a backing perp > 30 min -> WARN
       (cascade_cc buys it back; the watchdog checks that it succeeded).
     - orphan perps: positions on the exchange that are in no state file -> WARN
       (does not close them: it may be a manual trade).
  3. Internet outage: API errors do not count as bot crashes (the bots have their
     own retries); the audit is skipped; >30 min in a row without API -> WARN.
Launch: python watchdog.py            (live mode, spawns the bots)
        python watchdog.py --audit-once  (a single risk audit only, no spawning)
Kill-switch reset: delete the KILL_SWITCH.flag file and restart.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from alerts import alert, notify
from bybit_api import (market_order, option_cancel, option_instruments,
                       option_limit_order, option_positions, option_tickers,
                       public, round_qty, instruments_linear, round_step,
                       signed, spot_market_order, spot_symbols)

HERE = Path(__file__).resolve().parent
STATE = HERE / "state_watchdog.json"
KILL_FLAG = HERE / "KILL_SWITCH.flag"
WD_LOCK = HERE / "wd_lock.json"      # single-instance lock
SYSTEMD_WANTS = Path("/etc/systemd/system/multi-user.target.wants")
DD_KILL = 0.45            # emergency drawdown-from-peak threshold
NAKED_SPOT_MIN_USD = 500
CHECK_S = 60              # supervisor cycle
AUDIT_EVERY = 10          # audit once every N cycles

# (name, script+args, heartbeat path [file or folder], stale_minutes)
BOTS = [
    ("liq_collector", ["liq_collector.py"], "liq_live", 20),
    ("hepta", ["hepta_bot.py"], "logs/hepta.csv", 130),
    # ("gold", ["gold_legs_mt5.py"], "logs/gold_legs.csv", 10),
    #   ^ MT5 = Windows-only: on the Linux desk this leg does not and cannot exist.
    #     Put it back in the list only when a Windows host for MT5 appears.
    ("neutral", ["funding_neutral.py"], "logs/funding_neutral.csv", 130),
    ("harvester", ["funding_harvester.py"], "logs/funding_harvester.csv", 130),
    ("korea", ["korea_desk.py"], "logs/korea.csv", 130),
    ("unlock", ["unlock_shorter.py"], "logs/unlock.csv", 430),
    ("announce", ["announce_watcher.py"], "state_announce.json", 30),
    ("tracker", ["trade_tracker.py", "--loop"], "dashboard.txt", 10),
    ("iv_collector", ["options_iv_collector.py"], "iv_live", 20),
    ("pcp", ["pcp_monitor.py"], "logs/pcp_basis.csv", 20),
    ("cascade_cc", ["cascade_cc_bot.py"], "logs/cascade_cc.csv", 20),
    ("upbit_paper", ["upbit_paper.py"], "state_upbit.json", 10),
    ("fx_sentiment", ["fx_sentiment_collector.py"], "fx_sent", 40),
    ("ls_ratio", ["ls_ratio_bot.py"], "logs/ls_ratio.csv", 130),
    ("tg_command", ["tg_command_bot.py"], "tg_cmd_state.json", 10),
    ("leadlag_paper", ["leadlag_paper.py"], "state_leadlag.json", 10),
    ("options_leg", ["options_leg.py"], "state_options_leg.json", 15),
    ("crowd", ["crowd_collector.py"], "state_crowd.json", 40),
    ("prob", ["prob_logger.py"], "state_prob.json", 75),
    ("opt_detect", ["opt_detect.py"], "state_optdetect.json", 75),
    ("storm", ["storm.py"], "state_storm.json", 90),
    ("moex_storm", ["moex_storm.py"], "state_moex_storm.json", 30),
    ("tick_recorder", ["tick_recorder.py"], "state_tick_recorder.json", 15),
    ("lottery_paper", ["lottery_paper.py"], "state_lottery.json", 60),
    ("lottery_live", ["lottery_live.py"], "state_lotlive.json", 90),
    ("hl_fund_paper", ["hl_fund_paper.py"], "state_hlarb.json", 30),
    ("dex_collector", ["dex_collector.py"], "state_dex.json", 15),
    ("dia_probe", ["dia_probe.py"], "logs/dia_birth.csv", 30),
    # STOPPED 2026-09-07 (−EV, manually): removed from watchdog so it does not spam
    # ("dia_live_paper", ["dia_live_paper.py"], "state_dialive.json", 30),
    # STOPPED 2026-09-07 (−EV, manually): removed from watchdog so it does not spam
    # ("mldex_paper", ["mldex_paper.py"], "state_mldex.json", 90),
    ("listing_paper", ["listing_paper.py"], "state_listing.json", 60),
    # STOPPED 2026-09-07 (−EV, manually): removed from watchdog so it does not spam
    # ("dex_duck", ["dex_duck_paper.py"], "state_dexduck.json", 15),
    # ("dex_birth", ...): rejected 2026-09-05 (see REJECTED:
    #   tokens printed at $100M+ caps, relative EV -44%)
]

# Which bots the kill-switch shuts down. Collectors are not touched: their data
# cannot be recovered (exchanges have no replay). The tracker only reads, and the
# control panel must survive a kill, otherwise the user will not know the desk stopped.
TRADING_BOTS = {"hepta", "gold", "neutral", "harvester", "korea", "unlock",
                "announce", "cascade_cc", "ls_ratio", "lottery_live"}


def load_state():
    if STATE.exists():
        return json.loads(STATE.read_text())
    return {"peak_eq": 0.0}


def save_state(st):
    STATE.write_text(json.dumps(st, indent=2))


def hb_age_min(path: str) -> float:
    p = HERE / path
    try:
        if p.is_dir():
            files = list(p.glob("*"))
            if not files:
                return 1e9
            mt = max(f.stat().st_mtime for f in files)
        else:
            mt = p.stat().st_mtime
        return (time.time() - mt) / 60
    except Exception:
        return 1e9


def spawn(script_args):
    if os.name == "posix":
        # Under systemd, systemd owns the lifecycle (Restart=always):
        # spawning it ourselves = duplicating the bot. We only signal and observe.
        print(f"[wd] {script_args[0]}: not adopted as alive; on systemd we do "
              f"not spawn, relying on the unit's Restart=always", flush=True)
        return None
    return subprocess.Popen(
        [sys.executable, *script_args], cwd=str(HERE),
        creationflags=subprocess.CREATE_NEW_CONSOLE)


def _is_python(exe: str) -> bool:
    return Path(exe).name.lower().startswith("python")


def _match_bots(cmdlines) -> set:
    """Which bots are present among the argv of live processes.

    Match only on python processes and on the WHOLE FILE NAME. A substring
    search catches our own grep/bash/editor with the bot name in its
    arguments: the watchdog would consider a dead process alive and not restart it.
    """
    scripts = {}
    for name, args_, _, _ in BOTS:
        scripts.setdefault(args_[0], name)
    found = set()
    for argv in cmdlines:
        if not argv or not _is_python(argv[0]):
            continue
        for a in argv[1:]:
            bot = scripts.get(Path(a).name)
            if bot:
                found.add(bot)
    return found


def _proc_entries() -> list:
    """[(pid, argv)] of all live processes from /proc.

    No subprocess: under systemd (ProtectSystem=full, PrivateTmp) external
    utilities may be missing, but /proc is always there. Zombies have an empty
    cmdline, so they drop out on their own, and that is correct: a zombie is not a bot.
    """
    out = []
    try:
        entries = list(Path("/proc").iterdir())
    except OSError:
        return out
    for pid in entries:
        if not pid.name.isdigit():
            continue
        try:
            raw = (pid / "cmdline").read_bytes()
        except OSError:
            continue          # the process died between listing and reading
        argv = [a.decode("utf-8", "replace") for a in raw.split(b"\0") if a]
        if argv:
            out.append((int(pid.name), argv))
    return out


def _proc_cmdlines() -> list:
    return [argv for _, argv in _proc_entries()]


def _trading_pids(entries) -> list:
    """[(pid, bot_name)] among the processes, only those that place orders."""
    scripts = {args_[0]: name for name, args_, _, _ in BOTS
               if name in TRADING_BOTS}
    out = []
    for pid, argv in entries:
        if not argv or not _is_python(argv[0]):
            continue
        for a in argv[1:]:
            name = scripts.get(Path(a).name)
            if name:
                out.append((pid, name))
                break
    return out


def stop_trading_bots() -> list:
    """KILL under systemd: we stop the trading bots ourselves.

    On Windows the watchdog that owned the processes killed them. Here there is
    no owner, and Restart=always would bring them back up, so we send SIGTERM (the
    units run as the same user) and rely on ExecStartPre, which will
    not let them come up while KILL_SWITCH.flag is present.
    """
    if sys.platform == "win32":
        return []
    import os
    import signal
    stopped = []
    for pid, name in _trading_pids(_proc_entries()):
        try:
            os.kill(pid, signal.SIGTERM)
            stopped.append(name)
        except OSError as e:
            alert("CRITICAL", "kill", f"could not stop {name} "
                                      f"(pid {pid}): {e}")
    return stopped


def enabled_units(wants=SYSTEMD_WANTS) -> set:
    """Files of the bots enabled in systemd: alpha@<file without .py>.service."""
    try:
        names = [f.name for f in Path(wants).iterdir()]
    except OSError:
        return set()
    pre, suf = "alpha@", ".service"
    return {n[len(pre):-len(suf)] + ".py" for n in names
            if n.startswith(pre) and n.endswith(suf)}


def expected_bots(wants=SYSTEMD_WANTS) -> list:
    """Bots we are responsible for ON THIS machine.

    On the server these are only the units enabled in systemd: the home desk of
    16 bots did not move here in full, and reporting "5/16, 11 dead" is
    wrong. If systemd is not visible (Windows) or no unit matched, we
    return the whole list: an honest "checking all 16" is better than a false
    "0/0, all good".
    """
    enabled = enabled_units(wants)
    if not enabled:
        return BOTS
    return [b for b in BOTS if b[1][0] in enabled] or BOTS


def running_scripts() -> set:
    """Which bots are ACTUALLY running, by the command lines of python processes.
    A fresh heartbeat file != a live process (28.08: the watchdog adopted 4 dead
    processes closed seconds before the restart; their files were warm)."""
    if sys.platform != "win32":
        return _match_bots(_proc_cmdlines())
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" "
             "| ForEach-Object { $_.CommandLine }"],
            capture_output=True, text=True, timeout=30).stdout or ""
    except Exception:
        return set()
    return {name for name, args_, _, _ in BOTS if args_[0] in out}


# ---------------- risk audit ----------------

def equity_safe():
    try:
        r = signed("GET", "/v5/account/wallet-balance",
                   {"accountType": "UNIFIED"})
        return float(r["result"]["list"][0]["totalEquity"])
    except Exception:
        return None


def all_linear_positions():
    out, cursor = [], None
    while True:
        params = {"category": "linear", "settleCoin": "USDT", "limit": 200}
        if cursor:
            params["cursor"] = cursor
        r = signed("GET", "/v5/position/list", params)["result"]
        out += [p for p in r.get("list", [])
                if float(p.get("size") or 0) > 0]
        cursor = r.get("nextPageCursor")
        if not cursor:
            return out


def tracked_symbols() -> set:
    """All symbols that are listed in the bots' state files."""
    out = set()
    def load(name):
        p = HERE / name
        try:
            return json.loads(p.read_text()) if p.exists() else {}
        except Exception:
            return {}
    h = load("state_hepta.json")
    if h.get("calendar"):
        out |= {l["symbol"] for l in h["calendar"]["legs"]}
    out |= {p["symbol"] for p in h.get("flush", [])}
    if h.get("leadlag"):
        out.add(h["leadlag"]["symbol"])
    f = load("state_funding.json")
    out |= {p["symbol"] for p in f.get("pos", [])}
    n = load("state_neutral.json")
    out |= {p.get("symbol", p.get("perp", "")) for p in n.get("pairs", [])}
    k = load("state_korea.json")
    out |= {p["symbol"] for p in k.get("carry", [])}
    if k.get("fade"):
        out.add(k["fade"]["symbol"])
    u = load("state_unlock.json")
    out |= {p["symbol"] for p in u.get("pos", [])}
    a = load("state_announce.json")
    out |= {p["symbol"] for p in a.get("pos", [])}
    lr = load("state_lsratio.json")
    out |= {p["symbol"] for p in lr.get("pos", [])}
    ll = load("state_lotlive.json")            # live "duck": pos = {sym: {...}}
    out |= set(ll.get("pos", {}))
    out |= {x[0] for x in ll.get("pending", [])}   # planned opens (race condition)
    return {s for s in out if s}


def neutral_spot_bases() -> set:
    p = HERE / "state_neutral.json"
    try:
        st = json.loads(p.read_text()) if p.exists() else {}
        out = set()
        for pr in st.get("pairs", []):
            sym = pr.get("symbol", pr.get("perp", ""))
            if sym.endswith("USDT"):
                out.add(sym[:-4])
        return out
    except Exception:
        return set()


def audit_naked_spot():
    """TAC bug class: a coin without a hedge -> sell it."""
    try:
        r = signed("GET", "/v5/account/wallet-balance",
                   {"accountType": "UNIFIED"})
        coins = r["result"]["list"][0].get("coin", [])
    except Exception:
        return
    hedged = neutral_spot_bases()
    # BTC/ETH/USDC are the demo starting balances; leave them alone
    skip = {"USDT", "USDC", "BTC", "ETH"} | hedged
    spots = None
    for c in coins:
        coin = c["coin"]
        usd = float(c.get("usdValue") or 0)
        bal = float(c.get("walletBalance") or 0)
        if coin in skip or usd < NAKED_SPOT_MIN_USD or bal <= 0:
            continue
        if spots is None:
            spots = spot_symbols()
        sym = coin + "USDT"
        if sym not in spots:
            alert("WARN", "naked-spot",
                  f"{coin} ${usd:,.0f} unhedged, no spot pair: handle it manually!")
            continue
        qty = round_step(bal, *spots[sym])
        if qty <= 0:
            continue
        res = spot_market_order(sym, "Sell", qty,
                                f"wd-{coin[:8]}-{int(time.time())%100000}")
        ok = res.get("retCode") == 0
        alert("WARN", "naked-spot",
              f"naked spot {coin} ${usd:,.0f} -> sale "
              f"{'OK' if ok else 'FAIL ' + str(res.get('retMsg'))}")


def audit_naked_options():
    try:
        opts = option_positions()
    except Exception:
        return
    if not opts:
        return
    perps = {p["symbol"]: float(p["size"]) for p in all_linear_positions()}
    for o in opts:
        size = float(o.get("size") or 0)
        if size >= 0:
            continue                      # longs are not dangerous
        base = o["symbol"].split("-")[0] + "USDT"
        if perps.get(base, 0) < abs(size):
            alert("WARN", "naked-option",
                  f"short {o['symbol']} {size} without full perp backing "
                  f"(perp {perps.get(base, 0)}); cascade_cc should buy it back")


DUST_USD = 25.0


def is_dust(size: float, price: float) -> bool:
    """A tail worth less than DUST_USD is not a risk: the exchange does not even let
    you close it (min $5 per order), and a WARN every 10 minutes is noise that drowns
    out real alerts."""
    return abs(size * price) < DUST_USD


def audit_orphans():
    try:
        pos = all_linear_positions()
    except Exception:
        return
    tracked = tracked_symbols()
    orphans = [p["symbol"] for p in pos
               if p["symbol"] not in tracked
               and not is_dust(float(p.get("size") or 0),
                               float(p.get("markPrice") or 0))]
    if orphans:
        alert("WARN", "orphan-pos",
              f"positions outside state files ({len(orphans)}): "
              f"{', '.join(sorted(orphans)[:15])}")


def flatten_all(procs):
    """KILL-SWITCH: shut down the bots, close everything."""
    for name, p in procs.items():
        try:
            if p is not None:
                p.kill()
        except Exception:
            pass
    if not procs:                 # systemd mode: we have no processes
        stopped = stop_trading_bots()
        alert("CRITICAL", "kill",
              f"trading bots stopped: {len(stopped)} "
              f"({', '.join(sorted(stopped)) or 'none'})")
    # perps
    try:
        instr = instruments_linear()
        for p in all_linear_positions():
            side = "Sell" if p["side"] == "Buy" else "Buy"
            qty = float(p["size"])
            market_order(p["symbol"], side, qty, True,
                         f"kill-{p['symbol'][:6]}-{int(time.time())%100000}")
            time.sleep(0.05)
    except Exception as e:
        alert("CRITICAL", "kill", f"not all perps closed: {e}")
    # options (limit order crossing the spread)
    try:
        for o in option_positions():
            size = float(o.get("size") or 0)
            base = o["symbol"].split("-")[0]
            ticks = {t["symbol"]: t for t in option_tickers(base)}
            t = ticks.get(o["symbol"], {})
            side = "Buy" if size < 0 else "Sell"
            px = float(t.get("ask1Price" if side == "Buy" else "bid1Price")
                       or 0)
            if px > 0:
                option_limit_order(o["symbol"], side, abs(size), px,
                                   f"kill{int(time.time())%1000000}")
    except Exception as e:
        alert("CRITICAL", "kill", f"options not closed: {e}")
    # gold
    try:
        sys.path.insert(0, str(HERE.parent))
        from mt5_connector import MT5Connector
        m = MT5Connector()
        if m.connect():
            for magic in (320001, 320002, 320003, 320004):
                for p in m.get_open_positions(magic=magic):
                    m.close_position(p["ticket"], magic=magic)
            m.disconnect()
    except Exception as e:
        alert("CRITICAL", "kill", f"gold not closed: {e}")
    KILL_FLAG.write_text(datetime.now(timezone.utc).isoformat())
    alert("CRITICAL", "kill-switch",
          "DESK STOPPED AND CLOSED. To start: find the cause, "
          "delete KILL_SWITCH.flag, restart START_DESK.bat")


def risk_audit(st, procs) -> bool:
    """True = continue, False = kill-switch fired."""
    eq = equity_safe()
    if eq is None:
        st["api_fails"] = st.get("api_fails", 0) + 1
        if st["api_fails"] == 3:
            alert("WARN", "api", "Bybit API unavailable >30 min")
        return True
    st["api_fails"] = 0
    st["peak_eq"] = max(st.get("peak_eq", 0.0), eq)
    dd = 1 - eq / st["peak_eq"] if st["peak_eq"] > 0 else 0
    # Public-copy fix, found by tests/test_watchdog.py: in floating point 1 - 66/120 is 0.44999999999999996,
    # so a drawdown of exactly 45% did not fire. The tolerance makes ">= 45%" mean what it says.
    if dd >= DD_KILL - 1e-9:
        alert("CRITICAL", "kill-switch",
              f"drawdown {dd*100:.1f}% >= {DD_KILL*100:.0f}% "
              f"(equity ${eq:,.0f} from peak ${st['peak_eq']:,.0f})")
        flatten_all(procs)
        return False
    audit_naked_spot()
    audit_naked_options()
    audit_orphans()
    return True


# ---------------- supervisor ----------------

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--audit-once", action="store_true")
    a = ap.parse_args()
    st = load_state()

    if a.audit_once:
        print("[wd] one-off risk audit...", flush=True)
        risk_audit(st, {})
        save_state(st)
        print("[wd] audit finished (details: logs/alerts.csv)", flush=True)
        return

    if KILL_FLAG.exists():
        alert("CRITICAL", "watchdog",
              "KILL_SWITCH.flag exists: the desk will NOT start. "
              "Delete the flag after finding the cause.")
        return

    # ---- lock: a second watchdog does not start (on 27.08 two instances spawned
    #      duplicate bots). A fresh lock != a live watchdog: on a desk restart
    #      the old one is killed seconds before the new one starts (race on 28.08),
    #      so we WAIT and watch whether the lock gets updated ----
    if WD_LOCK.exists() and time.time() - WD_LOCK.stat().st_mtime < 180:
        print("[wd] found a fresh wd_lock; waiting up to 3 min to tell a live "
              "watchdog from one that was just closed...", flush=True)
        t0 = WD_LOCK.stat().st_mtime
        while True:
            time.sleep(10)
            m = WD_LOCK.stat().st_mtime if WD_LOCK.exists() else 0
            if m > t0:
                alert("CRITICAL", "watchdog",
                      "Another watchdog is ALIVE (lock is updating); this instance "
                      "exits. Not creating duplicates.")
                print("[wd] EXIT: a live watchdog is in another window", flush=True)
                return
            if time.time() - m >= 180:
                print("[wd] lock is dead (not updated); starting", flush=True)
                break
    WD_LOCK.write_text(str(time.time()))

    print(f"[wd] watchdog is starting {len(BOTS)} bots...", flush=True)
    procs, restarts, spawn_ts = {}, {}, {}
    adopted = 0
    alive_now = running_scripts()          # real processes, not files
    for name, args_, hb, _ in BOTS:
        # adopt ONLY if the process really exists AND the heartbeat is alive
        if name in alive_now and hb_age_min(hb) < 3:
            procs[name] = None
            spawn_ts[name] = time.time()
            adopted += 1
            print(f"[wd] {name}: really running; taken under supervision",
                  flush=True)
            continue
        procs[name] = spawn(args_)
        spawn_ts[name] = time.time()
        time.sleep(1.5)
    alert("INFO", "watchdog",
          f"desk started: {len(procs)} bots ({adopted} adopted as alive)")
    # TG startup message only if we have been silent for a long time: a series of
    # deploy restarts (or a crash loop) sent it "once an hour" and devalued the signal
    last = st.get("boot_notified_ts", 0)
    if time.time() - last > 6 * 3600:
        notify(f"🚀 ALPHA_DESK started: {len(procs)} bots "
               f"({adopted} adopted as alive)")
        st["boot_notified_ts"] = time.time()
        save_state(st)

    cycle_n = 0
    while True:
        time.sleep(CHECK_S)
        WD_LOCK.write_text(str(time.time()))
        cycle_n += 1
        now = time.time()
        # every ~10 min, check the ADOPTED ones (procs=None) against real
        # processes: a dead process with a warm file is caught in 10 min, not 2h
        alive_now = running_scripts() \
            if (cycle_n % AUDIT_EVERY == 1
                and any(v is None for v in procs.values())) else None
        for name, args_, hb, stale_min in BOTS:
            p = procs.get(name)
            dead = (p is not None and p.poll() is not None) or \
                   (p is None and alive_now is not None
                    and name not in alive_now)
            # grace: a freshly started bot is not judged by an OLD heartbeat;
            # a full staleness window must pass from the moment it was spawned
            grace_passed = now - spawn_ts.get(name, 0) > stale_min * 60
            stale = grace_passed and hb_age_min(hb) > stale_min
            if not dead and not stale:
                continue
            if p is not None and not dead and stale:
                try:
                    p.kill()
                except Exception:
                    pass
            hist = [t for t in restarts.get(name, []) if now - t < 3600]
            if len(hist) >= 5:
                if len(hist) == 5:
                    alert("CRITICAL", name,
                          "6th restart within an hour: bot paused for 1 hour")
                    hist.append(now)
                    restarts[name] = hist
                continue
            hist.append(now)
            restarts[name] = hist
            reason = "process died" if dead else \
                f"heartbeat stale ({hb_age_min(hb):.0f} min)"
            alert("WARN" if len(hist) > 1 else "INFO", name,
                  f"restart: {reason}")
            procs[name] = spawn(args_)
            spawn_ts[name] = now
        if cycle_n % AUDIT_EVERY == 0:
            if not risk_audit(st, procs):
                save_state(st)
                return
            save_state(st)


if __name__ == "__main__":
    main()
