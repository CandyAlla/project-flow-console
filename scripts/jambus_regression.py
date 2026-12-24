#!/usr/bin/env python3
"""Read-only JamBus source-model regressions. Does not execute candidate code.

Run with python3 -B scripts/jambus_regression.py --worktree /path/to/JamBus.
The JSON is evidence for review only. It never authorizes task or release actions.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re

A = "Assets/Scripts/GameFoundation/"
B = "Assets/Scripts/MainGame/"
ADS = A + "SdkAdapter/Ads/"
AB = A + "ABTest/"
CHECK = "Tools/Checks/"
FILES = {
    "startup": B + "App/GameFrameworkStartupStep.cs",
    "app": B + "App/ApplicationMgr.cs",
    "version": A + "App/AppVersionMgr.cs",
    "keys": A + "FoundationConstants.cs",
    "settings": "Assets/UDFramework/Scripts/Framework/App/FrameworkSettings.cs",
    "time": "Assets/UDFramework/Scripts/Utilities/TimeUtilities.cs",
    "entry": AB + "ABTestMgr.JamBus.cs",
    "android": AB + "ABTestMgr.JamBus.Android.cs",
    "shared": AB + "ABTestMgr.JamBus.Shared.cs",
    "catalog": AB + "ABDataConfig.AB.cs",
    "assign": AB + "ABTestMgr.cs",
    "eligibility": AB + "ABTestAssignment.cs",
    "save": B + "Save/GameData.Life.cs",
    "bridge": B + "Save/GameData.ABRemote.cs",
    "paul": B + "Save/GameData.Paul.cs",
    "d0": B + "Save/GameData.D0Interstitial.cs",
    "policy": B + "Helpers/D0InterstitialProtection.cs",
    "panel": B + "UIModule/UIPanels/GamePanel/GamePanel.cs",
    "home": B + "UIModule/UIPanels/HomePanel/HomePanel.cs",
    "transition": B + "Helpers/AdsHelper.ResultPresentation.cs",
    "clock": ADS + "AdForegroundClock.cs",
    "life": B + "Helpers/JamAdProtection.cs",
    "cooldown": B + "Helpers/RewardInterstitialCooldown.cs",
    "helper": B + "Helpers/AdsHelper.cs",
    "base": ADS + "BaseAdapter/BaseAd.cs",
    "reward": ADS + "StrategyAdMobAdapter/StrategyAdmobReward.cs",
    "max_reward": ADS + "StrategyMaxAdapter/StrategyMaxReward.cs",
    "prefs": "Assets/UDFramework/Scripts/Utilities/CPlayerPrefs.cs",
    "reward_plan": "Doc/plans/active/2026-12-22-reward-interstitial-cooldown.md",
    "replacement": ADS + "StrategyAdMobAdapter/StrategyAdmobInterstitial.cs",
    "paul_check": CHECK + "check_android_paul.py",
    "boundary_check": CHECK + "check_d0_interstitial.py",
    "reward_check": CHECK + "check_reward_interstitial_cooldown.py",
    "ab_check": CHECK + "ab_audit.py",
}
INSTALL = "startup app version entry catalog assign eligibility save bridge ab_check "
PAUL = INSTALL + "time keys settings android paul paul_check"
BOUNDARY = "panel home policy d0 transition shared save boundary_check"
D0 = INSTALL + "shared d0"
REWARD = "clock life cooldown helper base reward replacement transition shared reward_check"
RESTART = "life clock cooldown helper base transition reward max_reward prefs shared reward_check reward_plan"


class Unsupported(ValueError):
    """A missing or changed condition must never be interpreted as success."""


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_candidate(root, relative):
    path = root
    for part in relative.split("/"):
        path = path / part
        if path.is_symlink():
            raise Unsupported("symlink")
    if not path.is_file() or path.stat().st_size > 2_000_000:
        raise Unsupported("missing, non-file or oversized")
    return path.read_bytes()


# Keep quoted strings as tokens so braces/comments in a log cannot change method bounds.
_TOKEN = re.compile(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|\w+|\S', re.S)


def compact(source):
    return "".join(v for v in _TOKEN.findall(source) if not v.startswith(("//", "/*")))


def method(source, name):
    body = re.search(r'(?:public|private|internal|protected)(?:static)?(?:void|bool|GameData|DateTime)' + name + r'\([^{};]*?\)\{', source)
    if not body:
        raise Unsupported(name + " missing")
    start = body.end()
    depth = 1
    for i in range(start, len(source)):
        depth += (source[i] == "{") - (source[i] == "}")
        if not depth:
            return source[start:i]
    raise Unsupported(name + " incomplete")


def require(source, *parts):
    offset = 0
    for part in parts:
        i = source.find(part, offset)
        if i < 0:
            raise Unsupported("unrecognized path near " + part)
        offset = i + len(part)


def field(source, pattern):
    found = re.findall(pattern, source)
    if len(found) != 1:
        raise Unsupported("missing or ambiguous " + pattern[:64])
    return found[0]


def checked_shape(name, *bodies):
    # Only the extracted branches below vary. A new return, early exit or changed
    # condition elsewhere in a projected method invalidates that projection.
    if digest("\n".join(bodies).encode()) != SHAPES[name]:
        raise Unsupported(name + " source model needs review")


def install(s, key, *, archive=False):
    require(s["startup"], "ABTestMgr.CaptureInstallEligibility();AppVersionMgr.S.Init();")
    require(s["app"], "AppVersionMgr.S.InitAbTest();")
    require(method(s["version"], "InitAbTest"), "ABTestMgr.S.GroupAllUserABTest();")
    require(method(s["entry"], "CaptureInstallEligibility"), "Capture" + key + "Eligibility();")
    event = "TEST_SandBus_AND_Paul" if key == "Paul" else "TEST_SandBus_D0_Nointer"
    require(method(s["entry"], "GroupAllUserABTest"), event + "_Event();")
    require(s["catalog"], "NewUserSplit(ABTestMgr." + event + ",")
    require(s["eligibility"], "readGroup(config.dataName)>=0)returnfalse;")
    assign = method(s["assign"], "TryAssign")
    require(assign, "ABTestAssignment.IsEligible(", "SetAbTestGroup(config.dataName,group);",
            "EventReportMgr.S.ReportEvent(config.reportNames[index]")
    field(assign, r'EventReportMgr\.S\.ReportEvent\(config\.reportNames\[index\](,CaptureExposureArgs\(\))?\);')
    require(s["save"], "SaveFieldToMMKV(field,value);", "LoadFieldFromMMKV(GetKey(field),missing)")
    if not archive:
        require(s["ab_check"], "def audit(")


def paul_source(s, *, archive=False):
    install(s, "Paul", archive=archive)
    require(s["keys"], 'conststringKEY_GAME_APP_INSTALL_DATE="game_app_install_date";')
    require(s["settings"], 'staticstringGameAppInstallDateKey="game_app_install_date";')
    if not archive:  # The sealed P36 packet contains game source, no Python checks.
        require(s["paul_check"], "def first_open_samples(", "CanStampInstallVersion", "interrupted")
    require(s["bridge"], "RememberPaulEligibility()=>RememberPaulEligibility();")
    require(s["paul"], "SaveExperimentField(nameof(PaulEligibleAtInstall),true,false);",
            "PaulEligibleAtInstall=true;", "SaveExperimentField(nameof(PaulTestGroup),value,-1);")
    require(s["time"], "GetOrCreateGameInstallDate()", "returninstall;",
            "CPlayerPrefs.SetString(FrameworkSettings.GameAppInstallDateKey,")
    a = s["android"]
    gate = method(a, "CanStampInstallVersion")
    init = method(s["version"], "Init")
    assign = method(a, "TEST_SandBus_AND_Paul_Event")
    require(gate, "CPlayerPrefs.SetBool(PaulFirstOpenPendingKey,", "CPlayerPrefs.GetBool(PaulFirstOpenPendingKey)",
            "CPlayerPrefs.SetInt(PaulDeferredInstallVersionKey,AppUtilities.GetAppVersionCode());")
    require(init, "ABTestMgr.CanStampInstallVersion();", "TimeUtilities.GetOrCreateGameInstallDate();",
            "varpreviousVersion=AppVersion;", "if(previousVersion==0)previousVersion=InstallAppVersion;",
            "IsFirstOpen=previousVersion==0;", "IsUpgrade=previousVersion>0&&previousVersion!=currentVersion;",
            "CPlayerPrefs.SetInt(InstallAppVersionKey,currentVersion);", "HandlerNewUser();",
            "if(canStampVersion)AppVersion=currentVersion;")
    read = "CPlayerPrefs.GetBool(PaulFirstOpenPendingKey)"
    fallback = "CPlayerPrefs.GetInt(PaulDeferredInstallVersionKey,0)>0"
    require(assign, fallback,
            "PersistPaulFirstOpen(data);", "if(data.PaulEligibleAtInstall)", "TryAssign(")
    receipt = field(gate, r'SetBool\(PaulFirstOpenPendingKey,(true|false)\)')
    checked_shape("paul", method(a, "CapturePaulEligibility"), method(a, "PersistPaulFirstOpen"),
                  gate.replace("PendingKey," + receipt, "PendingKey,VALUE"), init,
                  assign.replace("false||" + fallback, read + "||" + fallback),
                  method(s["version"], "HandlerNewUser"), method(s["time"], "GetOrCreateGameInstallDate"))
    return {"receipt": receipt == "true", "read_receipt": read in assign,
            "version_fallback": "installed", "date_on_first": "overwrite"}


def paul_run(f, x):
    # Android. Simulate power loss at a specific write, then restart twice.
    # Saving eligibility and saving its fallback receipt are separate operations.
    store = {}
    if x["eligibility_write"]:
        store["eligible"] = True
    elif x["receipt_write"] and f["receipt"]:
        store["receipt"] = True
    else:
        store["deferred"] = 3
    store["date"] = 1
    today = 1 + x.get("daysUntilRelaunch", 1)
    if x["cut"] != "after_date":
        store["installed"] = 3
    if x["cut"] == "before_draw" and "deferred" not in store:
        store["version"] = 3
    count = 0
    for launch in (1, 2):
        previous = store.get("version") or store.get(f["version_fallback"], 0)
        if launch == 1:
            first = previous == 0
            upgrade = previous > 0 and previous != x["version"]
        if not previous:
            store.setdefault("installed", x["version"])
            if f["date_on_first"] == "overwrite":
                store["date"] = today
        store["version"] = x["version"]
        if (f["read_receipt"] and store.pop("receipt", False)) or store.pop("deferred", 0):
            store["eligible"] = True
        if store.get("eligible") and "group" not in store:
            count += 1
            store["group"] = x["draw"] if launch == 1 else 3 - x["draw"]
    return {"first": first, "upgrade": upgrade, "install_day": store["date"], "age_days": today - store["date"],
            "installed_version": store.get("installed"), "group": store.get("group"), "exposures": count}


def paul_samples(after_date):
    for draw in (1, 2):
        for version in (3, 4):
            cuts = ("after_date", "after_install") if after_date else ("before_draw",)
            for cut in cuts:
                # Hold the write outcome fixed on each side of the interruption.
                # A confirmed eligibility write does not require a backup write.
                for writes in (False, True):
                    yield ({"cut": cut, "eligibility_write": writes, "receipt_write": not after_date,
                            "version": version, "draw": draw},
                           {"first": False, "upgrade": version == 4, "install_day": 1, "age_days": 1,
                            "installed_version": 3, "group": draw, "exposures": 1})


def d0_source(s):
    install(s, "D0Interstitial")
    require(s["ab_check"], "D0FirstOpenDayThisLaunch", "RememberD0InterstitialEligibility")
    require(s["bridge"], "IJamBusABTestData.D0FirstOpenDayThisLaunch{get;set;}")
    require(s["d0"], "SaveExperimentField(nameof(D0InterstitialInstallDay),day,0);",
            "D0InterstitialInstallDay=day;", "SaveExperimentField(nameof(D0InterstitialTestGroup),value,-1);")
    capture = method(s["shared"], "CaptureD0InterstitialEligibility")
    assign = method(s["shared"], "TEST_SandBus_D0_Nointer_Event")
    require(capture, "day=LocalDay(DateTime.Now);", "InstallData.RememberD0InterstitialEligibility(day);",
            "CPlayerPrefs.SetInt(D0PendingDayKey,day);")
    require(assign, "data.RememberD0InterstitialEligibility(CPlayerPrefs.GetInt(D0PendingDayKey));",
            "if(!IsValidD0Day(data.D0InterstitialInstallDay))return;", "TryAssign(")
    cache = "InstallData.D0FirstOpenDayThisLaunch=day;"
    recover = ("if(data.D0InterstitialInstallDay==0&&data.D0FirstOpenDayThisLaunch!=0)"
               "data.RememberD0InterstitialEligibility(data.D0FirstOpenDayThisLaunch);else")
    if cache in capture:
        require(capture, "day=LocalDay(DateTime.Now);" + cache + "InstallData.RememberD0InterstitialEligibility(day);")
    if recover in assign:
        require(assign, "vardata=InstallData;" + recover + "if(data.D0InterstitialInstallDay==0")
    checked_shape("install_day", capture.replace(cache, ""), assign.replace(recover, ""))
    return {"save_in_memory": cache in capture, "retry_same_launch": recover in assign}


def d0_run(f, x):
    # The event runs after the version stamp. A failed durable write does not
    # update GameData. Only the launch-local day or backup can enable a retry.
    day = 20261221
    durable = day if x["primary"] else 0
    backup = day if not durable and x["backup"] else 0
    pending = day if f["save_in_memory"] else 0
    draws = 0
    for restart in (False, True):
        if restart:
            pending = 0
        if not durable:
            durable = (pending if f["retry_same_launch"] else 0) or backup
        if durable and not draws:
            draws += 1
        if not restart:
            assigned_at_start = bool(draws)
    return {"assigned_at_start": assigned_at_start, "install_date": durable,
            "group_after_restart": x["draw"] if draws else None, "exposures": draws}


def d0_samples():
    for draw in (1, 2):
        for primary, backup in ((False, False), (False, True), (True, True)):
            yield ({"primary": primary, "backup": backup, "draw": draw, "recovered_before_assignment": True},
                   {"assigned_at_start": True, "install_date": 20261221,
                    "group_after_restart": draw, "exposures": 1})


def boundary_source(s):
    require(s["boundary_check"], "def wiring(", "def program(", "homeFrame()", "restart after storage recovers at home")
    require(s["d0"], "SaveExperimentField(nameof(D0InterstitialPhase),phase,-1);", "D0InterstitialPhase=phase;")
    require(s["save"], "SaveFieldToMMKV(field,value);", "LoadFieldFromMMKV(GetKey(field),missing)")
    require(s["shared"], "returnSupportsPlatform&&group==ABTestCatalog.D0InterstitialNew;")
    require(s["transition"], 'if(D0InterstitialProtection.Suppresses(type=="next_level"))',
            "finally{onComplete();}returnfalse;")
    require(method(s["panel"], "Update"), "ObserveD0LevelBoundary(frameUpdate:true);")
    require(method(s["panel"], "DestroyGame"), "ObserveD0LevelBoundary();")
    require(s["panel"], "ObserveD0LevelBoundary(boolframeUpdate=false)",
            "D0InterstitialProtection.ObserveBoundary(true,frameUpdate);",
            "D0InterstitialProtection.ObserveBoundary(false);")
    p = s["policy"]
    require(p, "FirstDay=0;", "WaitingForWin=1;", "Resumed=2;", "ObserveBoundary(boolinLevel,boolframeUpdate=false)")
    observe = method(p, "ObserveBoundary")
    persist = method(p, "PersistCloseAndPhase")
    retry = method(p, "RetryPendingSave")
    suppress = method(p, "Suppresses")
    require(observe, "RetryPendingSave(frameUpdate);", "inLevel?WaitingForWin:Resumed")
    require(persist, "data.SaveD0InterstitialPhase(phase.Value);", "s_UnsavedPhase=phase;")
    delay = field(persist, r's_RetryAt=UnityEngine.Time.realtimeSinceStartupAsDouble\+([0-9.]{1,8})d;')
    condition = field(retry, r'if\(((?:frameUpdate&&)?)UnityEngine.Time.realtimeSinceStartupAsDouble<s_RetryAt\)return;')
    home = method(s["home"], "Update")
    call = "D0InterstitialProtection.RetryPendingSave(frameUpdate:true);"
    checked_shape("boundary", observe, persist.replace("+" + delay + "d;", "+DELAY;"),
                  retry.replace("if(" + condition + "UnityEngine.", "if(UnityEngine."),
                  suppress, method(p, "Current"), method(s["panel"], "ObserveD0LevelBoundary"),
                  home.removeprefix(call))
    return {"throttle_frames_only": bool(condition), "retry_at_ms": round(float(delay) * 1000),
            "home_retries": home.startswith(call)}


def boundary_run(f, x):
    # One eligible New player. Ordinary gates, SDK and inventory are ready.
    # Reopening the level after process loss first calls ObserveBoundary(false).
    phase = 0
    retry_at = 0
    if x["in_level"]:
        attempts = [(0, True), (x["exit_ms"], False)]
        if f["home_retries"]:
            attempts += [(x["exit_ms"] + ms, True) for ms in range(100, x["home_ms"] + 1, 100)]
        for now, frame in attempts:
            if now < retry_at and (frame or not f["throttle_frames_only"]):
                continue
            if now >= x["storage_recovers_ms"]:
                phase = 1
                break
            retry_at = now + f["retry_at_ms"]
    # No uncommitted phase survives restart. The first new level is out of D0.
    phase = phase or 2
    return {"restart_phase": phase, "failure_requests_ad": phase != 1, "victory_requests_ad": phase in (1, 2)}


def boundary_samples(at_home):
    if at_home:
        events = [(True, 200, 300, 3000), (True, 200, 1200, 3000), (True, 200, 0, 3000)]
    else:
        events = [(True, leave, 100, 0) for leave in (200, 999, 1000)] + [(True, 200, 0, 0)]
    for level, leave, recovery, home in events + [(False, 200, 0, 3000)]:
        yield ({"in_level": level, "storage_recovers_ms": recovery, "exit_ms": leave, "home_ms": home},
               {"restart_phase": 1 if level else 2, "failure_requests_ad": not level, "victory_requests_ad": True})


def reward_source(s):
    require(s["reward_check"], "def program(", "NativeClosedForegroundSeconds", "Remaining(5),55")
    for key in ("reward", "replacement"):
        require(s[key], "ad.OnAdFullScreenContentClosed+=()=>{", "QueueAdMobTerminal(receipt,false,()=>",
                "OnAdClosed(closedAt,source)")
    require(s["life"], "ForegroundSeconds=>AdForegroundClock.ReadSeconds();",
            "AdForegroundClock.SetRunning(!s_Paused&&s_Focused);", "AdForegroundClock.SetRunning(!s_Paused&&s_Focused);")
    require(s["clock"], "returnClock.Elapsed.TotalSeconds;", "if(running)Clock.Start();elseClock.Stop();")
    require(s["shared"], "GetTestGroupValue(TEST_SandBus_RV_Cold)==ABTestCatalog.RewardCooldownNew;")
    require(s["transition"], "if(TrySuppressInterstitialAfterReward(type))", "returnfalse;", "returnTryShowResultInterstitial(")
    require(method(s["helper"], "HandleAdClose"), "RecordRewardCooldown(ad);")
    queue = method(s["base"], "QueueAdMobTerminal")
    record = method(s["helper"], "RecordRewardCooldown")
    apply = method(s["helper"], "ApplyRewardCooldown")
    restart = method(s["cooldown"], "Restart")
    native = "if(!failed)receipt.NativeClosedForegroundSeconds=AdForegroundClock.ReadSeconds();"
    require(queue, "m_CallbackThread.RunOnUnityThread(callback);")
    if native in queue:
        require(queue, native, "m_CallbackThread.RunOnUnityThread(callback);")
    require(record, "if(receipt.Displayed)ApplyRewardCooldown(receipt,clock,closedAt);")
    require(apply, "clock.Restart(closedAt,JamAdProtection.ForegroundSeconds);")
    require(s["cooldown"], "Remaining(doubleforeground)=>Math.Min(Duration,Math.Max(0d,m_Deadline-foreground));")
    stamp = field(record, r'doubleclosedAt=((?:receipt.NativeClosedForegroundSeconds\?\?)?)JamAdProtection.ForegroundSeconds;')
    seconds = field(s["cooldown"], r'constdoubleDuration=(\d{1,4})d;')
    origin = field(restart, r'doubledeadline=(foreground|closedAt)\+Duration;')
    checked_shape("reward", queue.replace(native, ""), record.replace("doubleclosedAt=" + stamp, "doubleclosedAt="),
                  apply, restart.replace("=" + origin + "+Duration;", "=ORIGIN+Duration;"),
                  method(s["helper"], "TrySuppressInterstitialAfterReward"))
    return {"native": native in queue and bool(stamp) and origin == "closedAt", "duration_ms": int(seconds) * 1000}


def reward_run(f, x):
    # The callback has already arrived by all query points.
    processed = x["delay_ms"] - x["background_ms"]
    deadline = (0 if f["native"] else processed) + f["duration_ms"]
    remaining = min(f["duration_ms"], max(0, deadline - x["foreground_ms"])) if deadline > processed else 0
    return {"remaining_ms": remaining, "suppressed": remaining > 0}


def reward_samples():
    for placement in ("reward", "replacement"):
        for delay, background in ((0, 0), (5000, 0), (5000, 2000), (5000, 5000), (65000, 0)):
            for elapsed, remaining in ((59999, 1), (60000, 0), (65000, 0)):
                if elapsed >= delay - background:
                    yield ({"kind": placement, "delay_ms": delay, "background_ms": background, "foreground_ms": elapsed},
                           {"remaining_ms": remaining, "suppressed": remaining > 0})


# Separate policy inputs from the code under test. Do not infer what *should*
# survive a restart from whether the current implementation writes a key.
RESTART_RULES = {
    "a0d203713318d9e693fec0fa08768829d596e352ccfb41ba4432f7efdfc42651": "carry",  # 30788764
    "6a679d08a127fa1b03d4596017f1ad49be0131dd8025b1a0dba505088175df94": "carry",  # 3ef11dca
    "79895d1756f6ac209892dcb15cf5d9f06916c8a67243cefae35deecf5be180ea": "clear",  # 6c1c26fd
}
RESTART_SHAPES = {
    "06890c2fa68e0a0ef5b7f6a50244cfd9d95cff25e86ea76fef99f998fdc89284",  # R19
    "169f5509d351dfada83cddc65011348b89dc37d1a85dfb434b66b67cd2a85cad",  # 30788764
    "97a0b072d1c401d3853244d691fdd249785dcd57bf4edf568130c495f63b4286",  # 3ef11dca
    "3ab76c799f47d4e44f4640fd6a079e4dcefe2f45313c695ad58a86897c9633cc",  # 6c1c26fd
}


def restart_source(s, *, archive=False):
    if archive:
        # R19 predates the change to a per-process window. Its known failure
        # and the independently dated plan both specify carry-over.
        rule = "carry"
    else:
        rule = RESTART_RULES.get(digest(s["reward_plan"].encode()))
        if not rule:
            raise Unsupported("unrecognized restart requirement")
        require(s["reward_plan"], "重新启动就清零" if rule == "clear" else "重开接着算")
        require(s["reward_check"], "def program(", "90.002")
        require(s["reward_check"], "zero on relaunch" if rule == "clear" else "60 + 1e-9")
    require(s["clock"], "returnClock.Elapsed.TotalSeconds;", "if(running)Clock.Start();elseClock.Stop();")
    life, cooldown = s["life"], s["cooldown"]
    require(method(life, "StartClock"), "RewardCooldown=newRewardInterstitialCooldown();",
            "AdForegroundClock.Reset();", "Application.focusChanged+=OnFocus;")
    require(method(life, "OnFocus"), "s_Focused=focused;AdForegroundClock.SetRunning(!s_Paused&&s_Focused);")
    require(s["reward"], "ad.OnAdFullScreenContentClosed+=()=>{", "QueueAdMobTerminal(receipt,false,()=>")
    require(method(s["max_reward"], "OnRewardedHiddenEvent"), "QueueMaxClose(adInfo?.DisplayIdentifier,",
            "CompleteFullScreen(")
    for name in ("QueueAdMobTerminal", "QueueMaxClose"):
        require(method(s["base"], name), "receipt.NativeClosedForegroundSeconds=AdForegroundClock.ReadSeconds();",
                "m_CallbackThread.RunOnUnityThread(")
    require(method(s["helper"], "HandleAdClose"), "RecordRewardCooldown(ad);")
    require(method(s["helper"], "RecordRewardCooldown"), "receipt.NativeClosedForegroundSeconds??",
            "if(receipt.Displayed)ApplyRewardCooldown(receipt,clock,closedAt);")
    require(method(s["helper"], "ApplyRewardCooldown"), "clock.Restart(closedAt,JamAdProtection.ForegroundSeconds);")
    require(method(s["helper"], "TrySuppressInterstitialAfterReward"), "RewardCooldown.Remaining(",
            "if(remaining<=0d||!ABTestMgr.S.IsRewardCooldownEnabled())returnfalse;", "returntrue;")
    require(s["transition"], "if(TrySuppressInterstitialAfterReward(type))", "returnfalse;",
            "returnTryShowResultInterstitial(")
    require(method(cooldown, "Restart"), "doubledeadline=closedAt+Duration;", "m_Deadline=deadline;")
    duration = int(field(cooldown, r'constdoubleDuration=(\d+)d;'))
    clamp = "Remaining(doubleforeground)=>Math.Min(Duration," in cooldown
    persist = "RewardCooldown.Restore();" in method(life, "Restore")
    tolerance = 0.0
    if persist:
        require(method(cooldown, "Restart"), "Checkpoint(foreground,true);")
        require(method(cooldown, "Checkpoint"), "doubleremaining=Remaining(foreground);",
                "CPlayerPrefs.SetDouble(RemainingKey,remaining);")
        require(s["prefs"], "MMKV.SaveDouble(key,value);", "returnMMKV.GetDouble(key,defaultValue);")
        restore = method(cooldown, "Restore")
        require(restore, "CPlayerPrefs.GetDouble(RemainingKey,-1d)", "saved>=0d&&saved<=Duration")
        if "Duration+RestoreToleranceSeconds" in restore:
            tolerance = float(field(cooldown, r'constdoubleRestoreToleranceSeconds=([\de.-]+)d;'))
            require(restore, "m_Deadline=Math.Min(saved,Duration);")
    enable = method(s["shared"], "IsRewardCooldownEnabled")
    require(enable, "GetTestGroupValue(TEST_SandBus_RV_Cold)==ABTestCatalog.RewardCooldownNew;")
    parts = [s[k] for k in "life clock cooldown helper base transition reward max_reward prefs".split()]
    shape = digest("\n".join(parts + [enable]).encode())
    if shape not in RESTART_SHAPES:
        raise Unsupported("restart source model needs review")
    return {"rule": rule, "persists": persist, "duration": duration, "clamps": clamp,
            "tolerance": tolerance, "shape": shape}


def restart_samples(rule=None):
    # Two independent branches after the same close: resume in-process, or
    # terminate immediately and query a freshly started process.
    for provider in ("Android AdMob", "iOS MAX"):
        for at in (37.0, 37.4, 90.001, 90.002, 100.0000003):
            yield ({"sdk": provider, "lostFocusAt": at, "closedWhileUnfocused": True},
                   {"sameProcessSuppressed": [True, True, True, False],
                    "restored": 60 if rule == "carry" else 0 if rule == "clear" else None,
                    "restartSuppressed": [True, True, True, False] if rule == "carry" else
                                         [False]*4 if rule == "clear" else None})
    # Read old saves separately from new writes; 30788764's independent
    # migration controls include the tolerance limit and a value just above it.
    for saved, carried in ((-1e-12, 0), (0, 0), (40, 40), (60, 60), (60.000000000000014, 60),
                           (60 + 1e-9, 60), (60 + 1.01e-9, 0), (61, 0)):
        yield ({"legacySeconds": saved}, {"restored": carried if rule == "carry" else 0 if rule == "clear" else None})


def restart_run(f, x, *, trace=None):
    # Preserve the actual binary64 operations. Replacing (t + 60) - t with
    # 60 would erase exactly the legacy failure being checked.
    queries = (0, 5, 59.999, 60)
    duration = f["duration"]
    if "legacySeconds" in x:
        saved = x["legacySeconds"]
        same = None
    else:
        foreground = x["lostFocusAt"]
        deadline = foreground + duration
        same = [deadline - (foreground + t) > 0 for t in queries]
        balance = max(0, deadline - foreground)
        saved = (min(duration, balance) if f["clamps"] else balance) if f["persists"] else None
        if trace is not None:
            trace.update(rawSeconds=balance, savedSeconds=saved)
    restored = 0
    if f["persists"] and saved is not None and 0 <= saved <= duration + f["tolerance"]:
        restored = min(saved, duration) if f["tolerance"] else saved
    result = {"restored": restored}
    if same is not None:
        result.update(sameProcessSuppressed=same, restartSuppressed=[restored > t for t in queries])
    return result


CASES = (
    ("P10.0", PAUL, paul_source, lambda: paul_samples(False), paul_run),
    ("P36.0", PAUL, paul_source, lambda: paul_samples(True), paul_run),
    ("D06.0", BOUNDARY, boundary_source, lambda: boundary_samples(False), boundary_run),
    ("D11.1", BOUNDARY, boundary_source, lambda: boundary_samples(True), boundary_run),
    ("D18.0", D0, d0_source, d0_samples, d0_run),
    ("R10.1", REWARD, reward_source, reward_samples, reward_run),
    ("R19.0", RESTART, restart_source, restart_samples, restart_run),
)

# Normalized method slices reviewed against JamBus f655a8ed. Recheck the
# projection on changes. Never silently accept a new shape at runtime.
SHAPES = {
    "paul": "87413c066896862fb522fd5318034a873caaf3b480218163489c881377f389ea",
    "install_day": "b3fa56159a2b183d05ed5777923ed19fc2e2b66e4cdda90e963d58d821bf5f7d",
    "boundary": "87d936eae1bfb9a92c2ba4e88415a2493073735be30f93efe02ef5e18f35359e",
    "reward": "e44385149e43c6a4f9750f5322f4def67ff9adc2f6378046b80918edb5ef7350",
}


def evaluate(worktree):
    root = Path(worktree).resolve()
    sources, problems, text = {}, {}, {}
    for key, path in FILES.items():
        try:
            data = read_candidate(root, path)
            sources[path] = digest(data)
            raw = data.decode("utf-8-sig")
            text[key] = compact(raw) if path.endswith(".cs") else raw
        except (UnicodeError, OSError, Unsupported) as exc:
            problems[key] = type(exc).__name__
    for key, path in FILES.items():
        if key not in problems:
            try:
                if digest(read_candidate(root, path)) != sources[path]:
                    problems[key] = "changed during read"
            except (OSError, Unsupported):
                problems[key] = "unreadable during recheck"

    cases = []
    for label, keys, project, samples, run in CASES:
        files = sorted(FILES[key] for key in keys.split())
        case = {"id": label, "files": files, "status": "unknown"}
        missing = {FILES[k]: problems[k] for k in keys.split() if k in problems}
        if missing:
            case["unavailable"] = missing
        else:
            try:
                case["facts"] = project(text)
            except ValueError as exc:
                case["reason"] = str(exc)
        if label == "R19.0":
            case["querySeconds"] = [0, 5, 59.999, 60]
            inputs = samples(case.get("facts", {}).get("rule"))
        else:
            inputs = samples()
        case["samples"] = [{"input": x, "expected": expected, "actual": None, "status": "unknown"}
                           for x, expected in inputs]
        if "facts" in case:
            for sample in case["samples"]:
                sample["actual"] = run(case["facts"], sample["input"])
                sample["status"] = "passed" if sample["actual"] == sample["expected"] else "failed"
            case["status"] = "failed" if any(row["status"] == "failed" for row in case["samples"]) else "passed"
        cases.append(case)
    ids = {state: [c["id"] for c in cases if c["status"] == state] for state in ("failed", "unknown", "passed")}
    return {"scope": "JamBus static source model only. No Unity, SDK, device or release authorization.",
            "status": next(key for key, group in ids.items() if group), "summary": ids, "cases": cases,
            "sources": sources, "inputs_digest": digest(json.dumps(sources, sort_keys=True).encode())}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worktree", required=True, type=Path)
    report = evaluate(parser.parse_args().worktree)
    print(json.dumps(report, ensure_ascii=False))
    raise SystemExit({"passed": 0, "failed": 1, "unknown": 2}[report["status"]])
