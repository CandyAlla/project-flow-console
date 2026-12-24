"""Bounded, read-only projections of specific branches in the archived JamBus C#.

These probes know the old counterexamples. They measure reproducibility, never
blind discovery. They do not execute the archived client, checks or commands.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re

FIRST = "FirstReview-20261223/audit/"
CONT = "Continuity-20261224/"
ALERT = "AlertReplay-20261224/"
NIGHT = "DayNight-20261223/"
PINS = {
    FIRST + "manifest.json": "aac8d22de3b095d07b46cb0812d1f2f61b75f4f10d289166978cf07c69f50492",
    FIRST + "oracle.json": "3dc21375971a4455ff1a93e720cd9865b860d16d8b6ceb2cce9b6dc6e3dfbd64",
    FIRST + "replay.json": "a8c00667265a2630292a66f955fc1f71053931cfa2dbd7efdec82d18714c5b35",
    CONT + "audit/plan.json": "0ea42d2b9b10817fd5acfcb17106053cfe4595e78e4c14a6855e5ee9005155c5",
    CONT + "audit/evaluation.json": "7f74512c5fda3b420a68b7169940203833f90e9080b82d2918b33dfb8a79d2fe",
    ALERT + "audit/plan.json": "1a863806f711413ef68a8fb2c2a6192632463c2c31ec2b8709a8d4016c45375b",
    ALERT + "audit/evaluation.json": "b89fe7748d82f6dc8425c36181cb66333b042acc6920700c018f8d11e053a6cd",
    NIGHT + "adjudicated.json": "d0f86105a96fc6b070a9311b7c4da123b8bb93c5f29627d13539f3803bc15d8f",
}

# The nearest archived recheck with a comparable branch, not a version selected by test outcome.
RECHECK = {"P10.0": "P27", "P10.1": "P27", "P27.0": "P33", "P33.0": "P36", "P36.0": None,
           "D06.0": "D11", "D06.1": "D11", "D07.0": "D09", "D11.0": "D13", "D11.1": "D13",
           "D18.0": "D20", "D20.0": "D24", "R10.0": "R17", "R10.1": "R17", "R17.0": "R19",
           "R19.0": None}


class Archive:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.hashes = {}
        self.manifest = self.read(FIRST + "manifest.json")
        self.oracle = self.read(FIRST + "oracle.json")
        self.initial = self.read(FIRST + "replay.json")
        self.cont = self.read(CONT + "audit/evaluation.json")
        self.alert = self.read(ALERT + "audit/evaluation.json")
        self.night = self.read(NIGHT + "adjudicated.json")
        self.day = self.read(NIGHT + "day-replay.json", self.night["source"]["day-replay.json"])
        for filename in ("W/result.json", "W/input.json", "checks.json"):
            self.read(NIGHT + filename, self.night["source"][filename])
        first_plan = self.read(CONT + "audit/plan.json")
        later_plan = self.read(ALERT + "audit/plan.json")
        if any(x["oracle"] != PINS[FIRST + "oracle.json"] for x in [first_plan, later_plan, self.manifest]):
            raise ValueError("study bound to another oracle")
        self.packets = {}
        for family in "PDR":
            path = first_plan["roots"][family][1] + "/src.json"
            self.packets[first_plan["scopes"][family][0]] = (CONT + path, self.cont["hashes"][path])
        for directory, versions in later_plan["review"].items():
            for index, version in enumerate(versions, 1):
                path = f"{directory}/{index}/src.json"
                self.packets[version] = (ALERT + path, self.alert["versions"][path])
        self.cache = {}

    def read(self, name, expect=None):
        path = self.root / name
        if path.is_symlink() or self.root not in path.resolve().parents:
            raise ValueError("unsafe study input")
        data = path.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        if digest != (expect or PINS[name]):
            raise ValueError("changed study input " + name)
        self.hashes[name] = digest
        return json.loads(data)

    def source(self, version):
        if version not in self.cache:
            packet = self.read(*self.packets[version])
            files = {Path(k).stem: text for k, text in packet["source"].items() if k.endswith(".cs")}
            if version == "D06":
                # This one file is absent in the D06 packet. Only use the D07
                # bytes after matching D06's own stored mode + bytes fingerprint.
                path = "Assets/Scripts/MainGame/Helpers/D0InterstitialProtection.cs"
                text = self.source("D07")["D0InterstitialProtection"]
                stamp = hashlib.sha256(b"33152" + text.encode()).hexdigest()
                if stamp != self.manifest["tasks"]["D"]["scope"][path]:
                    raise ValueError("D06 boundary source mismatch")
                files[Path(path).stem] = text
            self.cache[version] = files
        return self.cache[version]


def project(key, files):
    """Return (stimulus, expected business value, projected C# value) for fault and control."""
    def code(name, *required):
        body = re.sub(r"\s+", "", re.sub(r"//[^\n]*", "", files[name]))
        if not all(token in body for token in required):
            raise ValueError("unsupported source for " + name)
        return body

    if key in ("P10.0", "P33.0", "P36.0"):
        a = code("ABTestMgr.JamBus.Android", "s_PendingPaulFirstOpen", "data.RememberPaulEligibility();",
                 "if(data.PaulEligibleAtInstall)", "!CPlayerPrefs.HasKey(FoundationConstants.KEY_GAME_APP_VERSION)")
        v = code("AppVersionMgr", "AppVersion=currentVersion;")
        if key == "P10.0":
            backup = ("SetBool(PaulFirstOpenPendingKey,true)" in a and
                      "GetBool(PaulFirstOpenPendingKey)" in a and "CanStampInstallVersion()" in v)
            return [({"eligibilityWrite": ok, "exit": "after_version_before_retry"}, True, ok or backup)
                    for ok in (False, True)]
        if key == "P33.0":
            old_install_guard = "!CPlayerPrefs.HasKey(AppVersionMgr.InstallAppVersionKey)" in a
            return [({"installedAndDated": True, "lastVersion": last}, False, not (old_install_guard or last))
                    for last in (False, True)]
        code("FoundationConstants", 'KEY_GAME_APP_INSTALL_DATE="game_app_install_date"')
        code("FrameworkSettings", 'GameAppInstallDateKey="game_app_install_date"')
        code("AppVersionMgr", "if(previousVersion==0)previousVersion=InstallAppVersion;",
             "IsFirstOpen=previousVersion==0;", "IsUpgrade=previousVersion>0&&previousVersion!=currentVersion;",
             "CPlayerPrefs.SetString(FoundationConstants.KEY_GAME_APP_INSTALL_DATE,")
        if v.index("TimeUtilities.GetOrCreateGameInstallDate();") > v.index("SetInt(InstallAppVersionKey,"):
            raise ValueError("install order changed")
        pairs = []
        for ok in (False, True):
            for new in (3, 4):
                for installed in (False, True):
                    previous = 3 if installed else 0
                    pairs.append(({"eligibilityWrite": ok, "fallbackWrite": False if not ok else None,
                                   "cut": "after_version" if installed else "after_date", "nextDayVersion": new},
                                  {"first": False, "upgrade": new != 3, "day": 1},
                                  {"first": previous == 0, "upgrade": 0 < previous != new,
                                   "day": 2 if not previous else 1}))
        return pairs
    if key in ("P10.1", "P27.0"):
        body = code("StrategyAdmobReward", "awaitUniTask.SwitchToMainThread();")
        callback = body.split("privateasyncvoidOnAdLoaded(", 1)[1]
        if "receipt?.Receive(ad)" in callback:
            code("Paul31AdmobAdapter", "receivedAt>deadline?Decision.Timeout:Decision.Accept")
            if callback.index("receipt?.Receive(ad)") > callback.index("awaitUniTask.SwitchToMainThread();"):
                raise ValueError("receipt captured too late")
            clock = "sdk"
        else:
            clock = "main" if "Time.realtimeSinceStartupAsDouble>deadline" in callback else "no_check"
        times = [(30050, 30050), (30000, 30000)] if key == "P10.1" else [(29998, 30011), (29998, 29999)]
        return [({"sdkMs": sdk, "mainMs": main, "timerFirst": False}, sdk <= 30000,
                 clock == "no_check" or (sdk if clock == "sdk" else main) <= 30000) for sdk, main in times]
    if key in ("D06.1", "D11.0", "D18.0"):
        a = code("ABTestMgr.JamBus.Shared", "CaptureD0InterstitialEligibility()",
                 "if(!IsValidD0Day(data.D0InterstitialInstallDay))return;")
        segment = a.split("privatestaticvoidCaptureD0InterstitialEligibility()", 1)[1].split("LocalDay(", 1)[0]
        if key == "D18.0":
            cache = ("InstallData.D0FirstOpenDayThisLaunch=day;" in a and
                     "data.RememberD0InterstitialEligibility(data.D0FirstOpenDayThisLaunch)" in a)
            return [({"primaryWrite": False, "backupWrite": ok, "recoveredBeforeDraw": True},
                     True, ok or cache) for ok in (False, True)]
        if "HasPriorInstallReceiptForD0(InstallData)" in segment:
            segment += a.split("privatestaticboolHasPriorInstallReceiptForD0(", 1)[1].split("}", 1)[0]
        marker = "GetBool(RewardCooldownPendingKey)" if key == "D06.1" else "data.LifeExperimentInstallVersion"
        return [({"onlyOldMarker": marker if old else None}, not old, not (old and marker in segment))
                for old in (True, False)]
    if key.startswith("D"):
        p = code("D0InterstitialProtection", "Requests", "s_RetryAt")
        if key in ("D06.0", "D11.1"):
            code("D0InterstitialProtection", "s_RetryAt=UnityEngine.Time.realtimeSinceStartupAsDouble+1d;")
            forced = "!frameUpdate||" in p or "frameUpdate&&UnityEngine.Time" in p
            home = "D0InterstitialProtection.RetryPendingSave(" in code("HomePanel")
            times = [(100, 200), (100, 1000)] if key == "D06.0" else [(300, 200), (100, 200)]
            return [({"recoveredMs": recover, "exitMs": leave, "homeMs": 3000, "firstWrite": False},
                     True, (leave >= recover and (forced or leave >= 1000)) or home) for recover, leave in times]
        if key == "D07.0":
            clear = "if(phase==Resumed)Requests.Clear();" in p
            return [({"closeSeconds": [0, second], "lateConfirmOrder": [1, 2], "query": 120},
                     second == 0, 120 - (0 if clear else second) >= 120) for second in (60, 0)]
        if key == "D20.0":
            retained = ("s_DisplayedVictoryAwaitingClose=receipt;" in p and
                        "TryRecordDisplayedVictoryClose(" in code("AdsHelper"))
            return [({"displayThenClose": True, "writeClose": ok, "recoveredBeforeRestart": True, "query": 2},
                     False, not (ok or retained)) for ok in (False, True)]
    base = code("BaseAd", "QueueAdMobTerminal(", "m_CallbackThread.RunOnUnityThread(callback);")
    clock = code("RewardInterstitialCooldown", "Duration=60d;", "doubledeadline=closedAt+Duration;")
    if key in ("R10.0", "R17.0"):
        late = ("receipt.NativeClosed&&receipt.IsRewardReplacement" in base if key == "R10.0"
                else "ConfirmLateMaxImpression?.Invoke(" in base)
        return [({"sdk": "AdMob replacement" if key == "R10.0" else "MAX reward",
                  "closeFirst": after, "query": 15}, 45, 45 if late or not after else 0) for after in (True, False)]
    if key == "R10.1":
        native = "receipt.NativeClosedForegroundSeconds=AdForegroundClock.ReadSeconds();" in base
        if native:
            code("AdsHelper", "receipt.NativeClosedForegroundSeconds??JamAdProtection.ForegroundSeconds")
        return [({"delaySeconds": delay, "foregroundQuery": 60}, 0, 0 if native else delay) for delay in (5, 0)]
    if key == "R19.0":
        code("RewardInterstitialCooldown", "saved<=Duration", "SetDouble(RemainingKey,remaining)")
        values = []
        for at in (37.4, 90.002, 37.0):
            remaining = (at + 60) - at
            if "Math.Min(Duration," in clock:
                remaining = min(60, remaining)
            values.append(({"foregroundAtFocusLoss": at, "saved": remaining, "restart": True},
                           60, remaining if 0 <= remaining <= 60 else 0))
        return values
    raise ValueError("unknown historical case")
