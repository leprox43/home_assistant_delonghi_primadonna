# Read-side audit: integration vs official app (APK v4.9.6)

This document compares how the integration **decodes the answers** sent by the
machine over BLE with how the official De'Longhi app (v4.9.6, decompiled with
jadx 1.5.7) decodes them. It lists what is missing or decoded differently and
proposes a change for each point.

- `APK/` = `_dev_sources_/decompiled_apk_v4.9.6/sources/` (obfuscated, class
  names are jadx's).
- `I/` = `custom_components/delonghi_primadonna/`.
- Line numbers refer to the integration at commit `d84106c` and to the jadx
  output of the APK.

Each finding is marked:

- **Confirmed**: read directly in the APK code.
- **Uncertain**: inferred, or the obfuscated code does not make it explicit.
- **Measured**: observed on real hardware, which wins over the APK.

---

## 1. Where the APK parses answers

| Role | APK location |
|---|---|
| V2 answer dispatcher (BLE, current machines) | `APK/j6/C2442d.java:626-780` (`L(byte[])`) |
| V1 answer dispatcher (older class) | `APK/j6/C2440b.java:425-520` (`K`) |
| Callbacks | `APK/it/delonghi/EcamServiceV2.java:132-380`, `APK/it/delonghi/EcamService.java:130-320` |
| Monitor frame models | `APK/it/delonghi/ecam/model/MonitorData.java`, `MonitorDataV2.java` |
| Alarm enum | `APK/m6/l.java` |
| Switch enum | `APK/m6/p.java` |
| Brewing progress (state/sub-state use) | `APK/it/delonghi/striker/homerecipe/beverages/viewmodel/brewing/BrewBeveragesViewModel.java:676-837` |
| Statistics screen | `APK/B7/e.java:280-560` |
| Settings screens | `APK/B7/d.java:700-1110`, `APK/it/delonghi/striker/homerecipe/machinesettings/view/*` |

Machine facts (profile count, grinders, protocol version, recipe counts) come
from the bundled `MachinesModels.json`, not from a BLE read. The APK has **no**
BLE read of serial number or firmware version, so the integration is not
missing one.

---

## 2. Monitor frames (0x70 v1, 0x75 v2)

### 2.1 Layout: matches the APK

`MonitorDataV2` (0x75, the 19-byte frames captured in `DEBUG_NOTES.md`):

| Field | Byte(s) | APK | Integration |
|---|---|---|---|
| Accessory / nozzle | 4 | `a()` `MonitorDataV2.java:46-52` | `device.py:111-133` ✅ |
| Switches | 5, 6 (LE, 16 bit) | `g()` `:118-138` | ✅ |
| Alarms | 7, 8, 12, 13 → bits 0-7, 8-15, 16-23, 24-31 | `b()` `:54-75` | ✅ |
| Machine state | 9 | `f()` `:104-116` | ✅ |
| Sub-state | 10 | `e()` `:90-102` | ✅ |
| Percentage | 11 | `d()` `:77-83` | ✅ |
| Bytes 14-16 | — | not read by the APK | not read ✅ |

`MonitorData` type 1 (0x70): alarms bytes 4-5, state byte 8, sub-state byte 9.
No switches, nozzle or percentage. The integration matches it, with the small
exceptions in §2.6.

The alarm index → name table (`const.py:60-89`) matches `APK/m6/l.java:18-56`
for bits 0-27. The switch byte/bit table (`machine_switch.py`) matches
`APK/m6/p.java:18-44`.

### 2.2 Missing machine states 16 and 17 — **Confirmed**

`BrewBeveragesViewModel.F()` (`:743-827`) and `D()` (`:676-737`) map:

| State | Sub-state | APK string / meaning |
|---|---|---|
| 16 | 2, 4 | `VIEW_C13_PREPARING_STATUS_16_2/16_4`: coffee delivery |
| 17 | 1, 2, 3 | `VIEW_C13_PREPARING_STATUS_17_1..3`: milk delivery |

The integration has neither in `MACHINE_STATUS` (`const.py:109-132`) nor in
the dispensing rule (`device.py:859-862`). Today the status sensor shows
`State 16`/`State 17` and `is_dispensing` stays `False`.

**Proposal:** add `16: "delivering_coffee"` and `17: "delivering_milk"` to
`MACHINE_STATUS`, add the translation keys, and count both as dispensing.

### 2.3 State 6 is not "brewing" — **Confirmed** (meaning of the state is uncertain)

`MonitorDataV2.m()` returns `f() == 6`. `APK/j6/AbstractC2443e.java:100-102`
puts it in the error map as `UNKNOWN_ALARM`, and
`BrewBeveragesViewModel.java:1030` treats it as an abnormal stop condition.
The integration names it `"brewing"` (`const.py:123`). (The longshot project
calls it *Recovery*; not verified.)

**Proposal:** rename the state to `"machine_error"` (new translation key) and
keep it out of the dispensing rule.

### 2.4 State 7 with sub-state 13 means "dispensing complete" — **Confirmed**

`BrewBeveragesViewModel.E()` (`:739-741`) maps state 7 sub-states 0/4 to
grinding, 7 to water heating, 8 to infusion, 11 to dispensing and **13 to
`icn_dispensing_complete`**. The integration counts every `state == 7 and
sub != 0` as dispensing (`device.py:860-862`). `DEBUG_NOTES.md` also has a
"finished / cancelled" frame with state 7, sub-state `0x0e` and 100 %
(sub-state 14 is not in the APK: **Uncertain**).

**Proposal:** with state 7, treat sub-states 13 and 14 as "not dispensing".

### 2.5 Alarm bits the app ignores — **Confirmed**

`MonitorDataV2.b()` (`:60-70`) drops every bit that `m6/l.a()` maps to
`IGNORE_ALARM` (`m6/l.java:72-136`):

> 7, 10, 13, 16, 20, 21, 23, 24, 26, 27, 28-31

The integration reports them, and `device.py:878-882` uses the **lowest set
alarm bit** as the status. Bit 13 (`tank_is_in_position`) has been seen in a
real capture, so the status sensor can show an alarm the app never shows.

In addition the app has *non-blocking* alarms that never hide the brewing
state (`AbstractC2443e.java:53-61` and `:149-170`): empty water tank (0),
coffee beans empty (5, 15), descale (2), replace filter (3), empty drip tray
(11), clean knob (14), expansion submodules (22), condense fan (25). In the
integration any alarm overrides the machine state. `DEBUG_NOTES.md:411`
notes that bit 14 stays set after every milk drink, so the status sensor
shows `clean_knob` instead of `ready`.

**Proposal:**

1. Keep the raw alarm bitmask (`self.service`, used by the descale binary
   sensor) unchanged.
2. When choosing the alarm shown in the status sensor, skip the ignored bits.
3. Show the machine state instead of the alarm when only *maintenance
   reminders* are set (descale 2, replace filter 3, clean knob 14) and the
   machine is ready or dispensing. Those bits are already exposed by their
   own entities. Blocking-type alarms (water tank, waste container, drip
   tray, beans) keep overriding the state, as they do today, because the user
   must act on them.

### 2.6 Switches — **Confirmed**

| Bit | Name | APK | Integration |
|---|---|---|---|
| 0 | WATER_SPOUT | excluded | excluded ✅ |
| 1, 2 | MOTOR_UP / MOTOR_DOWN | IGNORE (`m6/p.java:43-49`) | **reported** |
| 3 | COFFEE_WASTE_CONTAINER | used | used ✅ |
| 4 | WATER_TANK_ABSENT | used | used ✅ |
| 5 | KNOB | used | used ✅ |
| 6 | WATER_LEVEL_LOW | IGNORE | **reported** |
| 7 | COFFEE_JUG | IGNORE | **reported** |
| 8 | IFD_CARAFFE | excluded from list, read with `p()` to check carafe presence | excluded, **not exposed** |
| 9 | CIOCCO_TANK | as 8, chocolate container presence | excluded, **not exposed** |
| 10 | CLEAN_KNOB | used | used ✅ |
| 11, 12 | — | IGNORE | IGNORE ✅ |
| 13 | DOOR_OPENED | used | used ✅ |
| 14 | PREGROUND_DOOR_OPENED | used | used ✅ |

`machine_switch.py:61-62` cleared bits 2 and 9 when bit 11 was set. This rule
is not in the APK. `git log` traces it to fb37122, from a layout in which bit
9 was the waste container and bit 11 "beans empty"; both have been remapped
since, so it is a leftover. Bit 9 is now the chocolate container presence,
which the rule would have hidden, so it is **removed** (bit 2 is no longer
listed anyway).

**Proposal:** stop listing bits 1, 2, 6, 7 in the active-switches sensor, and
add two binary sensors, *Milk carafe* (bit 8) and *Chocolate container*
(bit 9), only fed by 0x75 frames.

### 2.7 v1 (0x70) leftovers — **Confirmed**, low impact

- `device.py:141` fills `switches` from bytes 9-10 for v1. The APK has no
  switches in v1 (`MonitorData.g()` returns `null`). The value is unused.
  **Proposal:** set it to 0 for v1.
- The APK's `l()` test reads alarm bytes 4-7 for v1, while `b()` and the
  integration only read 4-5. **Proposal:** none until a v1 capture shows
  non-zero bytes 6-7.

---

## 3. Statistics (0xA2)

The frame is decoded correctly: 6-byte entries (u16 id + u32 big-endian
value) from byte 4, request `0D 08 A2 0F idHi idLo n` with n ≤ 10, water
counter `raw / 2000` (`APK/j6/C2442d.java:690-701, 1515-1522`).

### 3.1 Coffee with milk counts only 3001 — **Confirmed**

The app shows `-3003` = 3001 + 3003 (`APK/B7/e.java:448, 463`), and the
integration already computes `statistics[-3003]` (`device.py:1275-1277`), but
the *Total Coffee with Milk* sensor reads `3001` (`sensor.py:40`).

**Proposal:** read `-3003` in the sensor (same unique id, so no entity
migration).

### 3.2 Milk cleaning counter: 111 vs 115 — **Measured: keep 111**

The app shows id **115** as `TOTAL_MILK_CLEANS` (`APK/B7/e.java:496-508`). The
integration reads **111** (`sensor.py:53`). On a Dinamica Plus ECAM 370.85.SB
id 111 is the counter that increases with each milk cleaning, so the
integration is right for that machine. The id may differ by model.

**Proposal:** no change. If owners of other models report 111 not moving,
add a second, disabled-by-default sensor for 115.

### 3.3 Other statistics — **Uncertain**

- The app shows 3017 (cold milk) and 3021 (chocolate) only on *maestosa*
  machines, 3025 (tea) on some families. The integration creates all of them
  on every machine. Low impact: they show 0.
- Striker-only sums 3047 + 3048 and 3080 + 3078 are never displayed by the
  integration; the label is lost in the decompile.

**Proposal:** no change for now.

---

## 4. Parameters (0x95)

The APK decodes a 0x95 answer as start id (u16, bytes 4-5) followed by
N = (len − 7) / 4 consecutive 32-bit big-endian values, id incrementing by
one per value (`APK/j6/C2442d.java:1424-1442`). Read requests use 0x95 for up
to 4 parameters and 0xA1 for 5-10 (answered with 0x95).

| Id | Meaning in the APK | Integration |
|---|---|---|
| 0x3F (63) | settings bitmask: 0x01 autostart (**inverted**: enabled when clear), 0x04 sounds, 0x08 cup light, 0x10 energy saving, 0x20 cup warmer (`MachineSettingsHomeFragment.java:520-555`) | reads 0x04/0x08/0x10 only |
| 0x32 (50) | water hardness (shown as value + 1) | write only |
| 0x3D (61) | coffee temperature 0-3 | write only |
| 0x3E (62) | auto power-off index 0-4 | write only |
| 0x40 / 0x41 | auto-on timer hour / minute | not used |
| 0x5F / 0x60 | machine clock hour / minute | not read (written with 0xE2) |
| 0xC2, 0x46 | **Uncertain** meaning | not used |

### 4.1 Multi-value 0x95 answers are truncated — **Confirmed**

`_handle_parameter_data` (`device.py:649-666`) only looks at the first
value and only for id 0x3F.

**Proposal:** decode every value in the frame into a `parameters` dict
(`{id: value}`) and dispatch by id.

### 4.2 Settings read back — **Confirmed**

The water hardness, temperature and auto-off selects are optimistic: if the
setting is changed on the machine, Home Assistant keeps the old value.

**Proposal:** at connection (next to the existing 0x3F read) read 0x32,
0x3D and 0x3E, and update the select entities from the answers.

### 4.3 Missing 0x3F bits — **Confirmed**

**Proposal:** expose *Cup warmer* (0x20) and *Auto start* (0x01, inverted) as
read-only binary sensors. Writing them needs testing on machines that have
the feature, so no switch is proposed yet. Write paths must keep preserving
unknown bits (`_switches_raw`), as they do today.

### 4.4 Clock and auto-on timer — **Uncertain value**

**Proposal:** not now. The clock is already synced by the integration; the
auto-on timer is not supported by every model.

---

## 5. Profiles (0xA4)

The integration parses names with a 4-byte header and a 21-byte stride (20
bytes UTF-16 name + icon byte), as the APK does on BLE (`J0`,
`APK/j6/C2442d.java:559-588`). On *striker* machines the APK uses `K0`
(`:590-624`) with a **22-byte** stride (name + icon + mug byte). The icon byte
is dropped by the integration.

The app decides with `z7/s.java:80-83` `r()`, which tests whether
`EcamMachine.c()` contains `striker`. `c()` is the catalog's **`appModelId`**
(`EcamMachine.java:218`), not its `type` (no `type` contains "striker"; the
catalog has 20 entries with `appModelId` `STRIKER_*`). All of them are
`Wi-Fi` or `NC` machines, and the config flow only offers `BT` ones, so no
selectable machine is affected today. The profile header is also 6 bytes
instead of 4 for Wi-Fi connections in the app (`J0`/`K0`: `i9`); the
integration only speaks BLE and keeps 4.

**Proposal:** use a 22-byte stride when the catalog `appModelId` contains
`striker`, and keep the icon id in the parsed profile data.

---

## 6. Acknowledgements and busy answers

| Answer | APK | Integration |
|---|---|---|
| 0x83 beverage | `b(bArr[4]==0, bArr[5]==0)` (`C2442d.java:634-637`) | ignored: a refused start is invisible |
| 0x90 parameter write | id u16 at 4-5, `bArr[6]==0` is success (`:640-642`) | ignored |
| 0xE2 set time | `bArr[4]==0` is success | ignored |
| 0xE1 busy | resends after 100 ms (`:1700-1730`) | counted as a successful reply |

**Proposal:**

- Log a warning when a 0x90, 0x83 or 0xE2 answer reports a failure.
- Treat 0xE1 as "busy": do not count it as the reply, retry the command
  after a short delay within the existing retry budget.

---

## 7. Answers not handled at all

| Answer | Content | Proposal |
|---|---|---|
| 0xA3 | checksums of recipe quantities, custom recipes, names | parse and log; useful later for cheap change detection |
| 0xA6 | recipe quantities per profile/beverage (ingredient id, value pairs) | parse into a data structure; no entity yet |
| 0xB0 | per-recipe min / default / max quantities | parse into a data structure; it would let beverage starts stop being hard-coded |
| 0xA8 | recipe priorities | ignore (no request builder found in the APK) |
| 0xAA / 0xA1 | recipe / custom beverage names | ignore for now |
| 0xA5 / 0xAB | name write acks | not needed (the integration never writes names) |
| 0xB9 / 0xBA / 0xBB | bean system (Wi-Fi models) | ignore |
| 0xD2 | parameter list, parsed like 0x95 | decode with the same parser as 0x95 |

---

## 8. Summary of proposed changes

| # | Change | Impact |
|---|---|---|
| 1 | States 16 and 17, counted as dispensing | wrong status and dispensing sensor during coffee/milk delivery |
| 2 | State 6 renamed `machine_error` | wrong label |
| 3 | State 7 sub-state 13/14 not dispensing | dispensing sensor stays on after the drink |
| 4 | Skip ignored alarm bits; maintenance reminders don't hide ready/dispensing | status sensor shows alarms the app hides |
| 5 | Drop switches 1, 2, 6, 7; add carafe and chocolate container sensors | spurious active switches; missing presence info |
| 6 | v1 switches set to 0 | cosmetic |
| 7 | *Total Coffee with Milk* uses 3001 + 3003 | under-counted |
| 8 | Generic multi-value 0x95 / 0xD2 decoder | truncated answers |
| 9 | Read back water hardness, temperature, auto-off | selects out of sync |
| 10 | Cup warmer and auto-start binary sensors | missing information |
| 11 | 22-byte profile stride on striker machines, keep icon id | corrupted names on striker |
| 12 | Check 0x83 / 0x90 / 0xE2 results, handle 0xE1 busy | silent failures |
| 13 | Parse 0xA3, 0xA6, 0xB0 | groundwork for dynamic recipes |

Not proposed: milk cleaning id change (111 is measured correct on Dinamica
Plus), clock / auto-on timer, bean system, name writes, v1 alarm bytes 6-7.

---

## 9. Issues found in Home Assistant logs

Not an APK comparison: these come from the Home Assistant logs of a Dinamica
Plus ECAM 370.85.SB running the integration as it was on `master`, covering
2026-12-16 to 2026-12-22. Findings marked **Measured**.

### 9.1 Statistics timeouts — **Measured**

`update_statistics` runs at most every 60 s and sends five requests in
sequence (100 x10, 110 x10, 3000 x10, 3017 x10, 3077 x4). The log has 1013
"Timeout waiting for a reply to the statistics command" warnings. Each one
waited the generic 10 s with the BLE lock held, and the first timeout aborted
the whole sequence (`if not await ...: return`).

Correlated with the machine state (0x75 byte 9) on 2026-12-22, timeouts per
requests sent:

| Range | Standby (state 0) | Ready (state 7) |
|---|---|---|
| 100 | 20 / 205 | 4 / 168 |
| 110 | 102 / 185 | 2 / 164 |
| 3000 | 13 / 83 | 1 / 163 |
| 3017 | 70 / 70 (never answers) | 20 / 162 |
| 3077 | never reached | 2 / 142 |

Good replies arrive in about 200 ms. In standby the counters cannot change,
so polling there only costs BLE time. Even when ready, 3017 fails about 12 %
of the time.

On this model ids 3077-3080 do not exist: the machine answers with ids
23000-23003 (the first id of a reply is the next existing id). This is
harmless and not special-cased.

### 9.2 "Update of switch.…_energy_save_mode is taking over 10 seconds" — **Measured**

582 warnings. `SettingsBackedSwitch.async_update` awaited `update_switches()`,
whose `send_command` waits for the shared BLE lock, held by a statistics
request in its 10 s timeout (9.1). The settings read-back of 4.2
(`update_settings`, from the selects) and the switches sensor had the same
shape.

### 9.3 INFO noise — **Measured**

`device.py` logged every sent command, every changed received frame and every
event at INFO: about 17,000 lines. Connect/disconnect (9 lines), beverage
starts and the discovery line are rare and useful and stay at INFO.

### 9.4 Not caused by the integration

- **Bluetooth adapter missing** on 2026-12-16 (hci0 gone): host side, nothing
  to fix here; the integration already logged it and reconnected later.
- **Duplicated BLE notification chunks** on 2026-12-17, which made frames
  fail the CRC check and be discarded. Not seen again since 2026-12-19 and
  not reproduced, so **not fixed**. If it comes back, the first suspect is
  the adapter / proxy delivering a notification twice.
- **Supervisor shutdown errors** while Home Assistant stopped: Supervisor and
  host, unrelated to the integration.

### 9.5 Fixes

| Issue | Commit |
|---|---|
| 9.1 | `Poll statistics only while the machine is on, skip unanswered ranges` |
| 9.2 | `Read the settings in the background instead of inside entity updates` |
| 9.3 | `Log every command, frame and event at DEBUG instead of INFO` |

What they do:

- Statistics are not polled while the latest monitor frame says the machine is
  off, except for one full read when none has been read yet. Waking up lifts
  the 60 s throttle so the first read after it is immediate.
- A range without a reply is skipped; the sequence goes on.
- Statistics wait 3 s for a reply instead of 10 s (only 0xA2; other commands
  keep 10 s).
- One unanswered range is logged at DEBUG; a WARNING is logged only when a
  whole cycle got no reply.
- Entities call `schedule_switches_update` / `schedule_settings_update`: the
  existing throttled reads run as one background task owned by the device,
  cancelled on unload with the status and statistics tasks.
- Per-command, per-frame and per-event logs are DEBUG.
