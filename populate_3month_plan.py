#!/usr/bin/env python3
"""
Populate Form Forward 3-Month Offseason Training Plan:
Nov 11, 2026 -> Jan 24, 2027 (75 Days).

Key Directives:
1. Virtual races (Zwift/ECRO) are treated strictly as high-intensity interval workouts, NOT target events.
   - No pre-race tapers, openers, or delicate rest days.
   - Wrap race sessions with proper warmup + post-race Z2 endurance extensions.
2. Build & maintain real offseason fitness:
   - Weekly volume ~450–500 TSS/week to keep CTL strong (building from 60 to 65–68).
   - Tuesdays: True 60–75 min Sweet Spot / Tempo workouts (~70–75 TSS).
   - Thursdays: Solid 60 min Zone 2 Aerobic Endurance (~50–55 TSS) / Trail run in Nov.
   - Fridays: 45 min Aerobic Base Spin (~35–40 TSS) or rest.
   - Sundays: 120–135 min Long Aerobic Endurance Base rides (~115–130 TSS) in Dec/Jan.
3. November priorities preserved:
   - Trail runs prioritized in Nov.
   - Mountain Quest Summit Attempt on Sunday, Nov 22 (10 mi / 2,400 ft gain, 180m, 180 TSS).
   - Saturday, Nov 21 ECRO R6 kept easy/aerobic (80m, 75 TSS) to preserve fresh legs for summit.
4. 100% duration math compliance: [warmup] X min + [main set] Y min + [cooldown] Z min == duration_minutes.
"""

import sqlite3
import json
import re
import os
import sys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "training.db")

def parse_and_validate_durations(duration, notes):
    if duration == 0:
        return True
    
    w_match = re.search(r'\[warmup\]\s*(\d+)\s*min', notes, re.IGNORECASE)
    m_match = re.search(r'\[main set\]\s*(\d+)\s*min', notes, re.IGNORECASE)
    c_match = re.search(r'\[cooldown\]\s*(\d+)\s*min', notes, re.IGNORECASE)
    
    if not (w_match and m_match and c_match):
        print(f"Warning: Could not parse standard segments from: {notes[:60]}...")
        return False
        
    w = int(w_match.group(1))
    m = int(m_match.group(1))
    c = int(c_match.group(1))
    
    if w + m + c != duration:
        print(f"MATH ERROR: {w} + {m} + {c} = {w+m+c} != duration {duration} | {notes[:60]}")
        return False
    return True

PLAN = {
    # ─── NOVEMBER 2026: TRAIL RUN PRIORITY & ECRO RACES AS WORKOUTS ───
    "2026-11-11": {
        "name": "🏁 ECRO R3 ITT — Wandering Flats (Workout: Threshold ITT + Z2 Base)",
        "type": "Race",
        "tss": 75.0,
        "duration_minutes": 70,
        "notes": "[warmup] 15 min progressive warm-up building 140W to 220W with 3x30s spin-ups | [main set] 45 min: 25 min all-out ITT pacing on Wandering Flats (25.2km, 255-275W threshold) + 20 min immediate Z2 aerobic endurance ride (180-200W) | [cooldown] 10 min easy spin below 130W | [context] Wednesday high-intensity workout. Race ITT hard as a sustained threshold block, followed immediately by 20 min aerobic endurance to bank base miles. | [race link] https://ecro.app/rider/races/7U7u8ArIpXXulRNyc24w"
    },
    "2026-11-12": {
        "name": "Rolling Trail Run — Building Aerobic Volume",
        "type": "planned",
        "tss": 60.0,
        "duration_minutes": 65,
        "notes": "[warmup] 5 min easy walk + dynamic leg swings | [main set] 55 min continuous rolling trail run (5 miles, target pace 11:00–12:30/mi, hike steep pitches freely, smooth aerobic effort) | [cooldown] 5 min walk, shake out legs | [context] Thursday trail run priority. Aerobic volume on trail terrain. Keep heart rate low and focus on foot placement."
    },
    "2026-11-13": {
        "name": "Aerobic Base Spin — Active Flush",
        "type": "planned",
        "tss": 40.0,
        "duration_minutes": 50,
        "notes": "[warmup] 5 min easy spin 130-150W | [main set] 40 min steady Z2 aerobic spin (165-190W, 90 rpm) | [cooldown] 5 min easy spin below 130W | [context] Friday aerobic base miles. Smooth cadence to keep legs loose."
    },
    "2026-11-14": {
        "name": "🏁 ECRO R4 — Out And Back Again (Workout: Pack Race + Post-Race Z2)",
        "type": "Race",
        "tss": 105.0,
        "duration_minutes": 95,
        "notes": "[warmup] 15 min progressive warm-up 150-210W with 3x20s openers | [main set] 70 min: 50 min aggressive pack race on Out And Back Again (42.2km, sweet spot & threshold surges 220-280W) + 20 min steady Z2 endurance extension (185W) | [cooldown] 10 min easy spin below 130W | [context] Saturday high-intensity workout. Race hard in the peloton, then stay in the saddle for 20 min of Z2 endurance miles. | [race link] https://ecro.app/rider/races/f3rROqfMF03TjTBHc3kq"
    },
    "2026-11-15": {
        "name": "Long Trail Run — Hill Climb Adaptation",
        "type": "planned",
        "tss": 85.0,
        "duration_minutes": 90,
        "notes": "[warmup] 10 min easy flat jog, target pace ~12:00/mi | [main set] 70 min rolling & climbing trail run (6–7 miles, 400–600 ft elevation gain, target pace 11:30–13:00/mi, power hike steep pitches) | [cooldown] 10 min easy jog + walk | [context] Sunday long trail run. Key vertical and muscular adaptation session for summit week."
    },
    "2026-11-16": {
        "name": "Rest / Off",
        "type": "planned",
        "tss": 0.0,
        "duration_minutes": 0,
        "notes": "Mandatory Monday rest day. Full physical and neural recovery after the 95m ride + 90m trail run weekend."
    },
    "2026-11-17": {
        "name": "Trail Run — Sustained Hill Tempo",
        "type": "planned",
        "tss": 55.0,
        "duration_minutes": 55,
        "notes": "[warmup] 5 min easy walk + jog | [main set] 45 min hilly trail run (4 miles, target pace 11:30–12:30/mi, steady effort on ascents) | [cooldown] 5 min walk + hip mobility | [context] Tuesday trail run priority. Aerobic hill volume."
    },
    "2026-11-18": {
        "name": "🏁 ECRO R5 — Laps, Camera, Traction (Workout: Circuit Intensity + Z2)",
        "type": "Race",
        "tss": 85.0,
        "duration_minutes": 75,
        "notes": "[warmup] 15 min progressive warm-up 140-210W with 2 fast spin-ups | [main set] 50 min: 25 min circuit race intensity (26.4km, punchy laps, 240-290W) + 25 min steady Z2 aerobic continuation (180-200W) | [cooldown] 10 min easy spin below 130W | [context] Wednesday high-intensity workout. Punchy crit-style race followed immediately by 25 min aerobic base riding. | [race link] https://ecro.app/rider/races/1Uh0bpynma1dbirUFvmZ"
    },
    "2026-11-19": {
        "name": "Mountain Introduction Run — Sustained Vertical (~1,200 ft)",
        "type": "planned",
        "tss": 65.0,
        "duration_minutes": 75,
        "notes": "[warmup] 10 min easy flat approach jog, pace ~12:30/mi | [main set] 50 min sustained uphill trail climb targeting ~1,200 ft gain (~4 miles, power hike steep pitches freely, target uphill pace 18:00–22:00/mi) | [cooldown] 15 min controlled descent back to trailhead, pace ~14:00–16:00/mi | [context] Goal rehearsal run. Half the total summit gain to test pacing, gear, and nutrition 72h out from Sunday's summit attempt."
    },
    "2026-11-20": {
        "name": "Rest / Off — Pre-Summit Prep",
        "type": "planned",
        "tss": 0.0,
        "duration_minutes": 0,
        "notes": "Full rest day. Hydrate, prep summit gear, rest legs completely for the big weekend."
    },
    "2026-11-21": {
        "name": "🏁 ECRO R6 — Pacific Pursuit (Easy Aerobic Spin)",
        "type": "Race",
        "tss": 75.0,
        "duration_minutes": 80,
        "notes": "[warmup] 10 min progressive spin 140-180W | [main set] 65 min steady Z2/low Z3 aerobic paceline effort (180-210W, ~65-75% FTP) — sit in wheels, do NOT surge or contest sprints | [cooldown] 5 min spin down below 130W | [context] ECRO R6 (54.2 km / 381 m). Per athlete instruction: strictly an easy aerobic spin in the draft to preserve legs for tomorrow's mountain summit. | [race link] https://ecro.app/rider/races/UH9BgwgeiBBUpktpEgyI"
    },
    "2026-11-22": {
        "name": "🏔️ Mountain Quest Summit Attempt (10mi / 2,400 ft)",
        "type": "Race",
        "tss": 180.0,
        "duration_minutes": 180,
        "notes": "[warmup] 15 min easy flat approach jog/walk to base, target pace ~13:00/mi | [main set] 105 min sustained climb to summit (~5 miles, ~2,400 ft gain, power hike steep pitches, run rolling sections, fuel every 30 min) | [cooldown] 60 min controlled descent back to trailhead (~5 miles, ~16:00–18:00/mi, protect knees and quads) | [context] 🎯 GOAL DAY. Mountain Summit Quest. Hike what you need to hike; reaching the summit with steady pacing is the primary objective today."
    },
    "2026-11-23": {
        "name": "Rest / Off — Post-Summit Recovery",
        "type": "planned",
        "tss": 0.0,
        "duration_minutes": 0,
        "notes": "Full rest. You just summited a mountain. Eat, hydrate, sleep, celebrate."
    },
    "2026-11-24": {
        "name": "Active Recovery Spin — Leg Flush",
        "type": "planned",
        "tss": 35.0,
        "duration_minutes": 45,
        "notes": "[warmup] 5 min easy spin below 130W | [main set] 35 min gentle Z1-Z2 spin (130-160W, 90-95 rpm) to flush metabolic waste from summit run | [cooldown] 5 min easy spin below 120W | [context] Post-summit flush spin. Keep cadence light and fluid."
    },
    "2026-11-25": {
        "name": "🏁 ECRO R7 — One Ride to Rule Them All (Workout: Rolling Race + Z2)",
        "type": "Race",
        "tss": 95.0,
        "duration_minutes": 85,
        "notes": "[warmup] 15 min build 150-200W with 2x30s spin-ups | [main set] 60 min: 40 min punchy rolling race effort (40.4km, sweet spot & threshold climbs 230-280W) + 20 min steady Z2 aerobic riding (185W) | [cooldown] 10 min easy spin below 130W | [context] Wednesday high-intensity workout. Post-summit racing return; test legs on climbs then add 20m base. | [race link] https://ecro.app/rider/races/hsSSm8A1jdIRMU1t2aKA"
    },
    "2026-11-26": {
        "name": "Rest / Off — Thanksgiving 🦃",
        "type": "planned",
        "tss": 0.0,
        "duration_minutes": 0,
        "notes": "Happy Thanksgiving! Rest, recover, and enjoy time with family and food."
    },
    "2026-11-27": {
        "name": "Aerobic Base Ride — Steady Endurance",
        "type": "planned",
        "tss": 50.0,
        "duration_minutes": 60,
        "notes": "[warmup] 10 min easy spin 140-170W | [main set] 45 min steady Z2 aerobic endurance (180-200W, 90 rpm) | [cooldown] 5 min spin down below 130W | [context] Friday base miles. Straight aerobic work — no delicate openers."
    },
    "2026-11-28": {
        "name": "🏁 ECRO R8 — Four Foalsmen (Workout: Epic Race + Z2 Extension)",
        "type": "Race",
        "tss": 135.0,
        "duration_minutes": 130,
        "notes": "[warmup] 15 min progressive warm-up 150-210W with 3x30s revs | [main set] 105 min: 85 min epic race effort (70.2km, sustained climbs 230-280W, pack drafting) + 20 min steady Z2 endurance spin (180W) | [cooldown] 10 min easy spin below 130W | [context] Saturday high-intensity workout. Series 1 Finale. Longest race of Series 1 + post-race endurance miles. | [race link] https://ecro.app/rider/races/Id9FFKg507fbwXaVAqQq"
    },
    "2026-11-29": {
        "name": "Long Aerobic Base Ride",
        "type": "planned",
        "tss": 90.0,
        "duration_minutes": 105,
        "notes": "[warmup] 10 min easy spin 140-170W | [main set] 85 min steady Z2 aerobic endurance (185-205W, 90 rpm) | [cooldown] 10 min easy spin below 130W | [context] Sunday aerobic endurance ride. Locking in a strong 460+ TSS week."
    },
    "2026-11-30": {
        "name": "Rest / Off",
        "type": "planned",
        "tss": 0.0,
        "duration_minutes": 0,
        "notes": "Mandatory Monday rest day. End of November block. Transition to December cycling power build."
    },

    # ─── DECEMBER 2026: CYCLING BASE & SWEET SPOT (RACES AS HARD WORKOUTS) ───
    "2026-12-01": {
        "name": "Sweet Spot Intervals — 3x12 min",
        "type": "planned",
        "tss": 75.0,
        "duration_minutes": 70,
        "notes": "[warmup] 10 min progressive warm-up 140-190W | [main set] 50 min structured work: 3x12 min sweet spot (235-245W, ~88% FTP) with 4 min recoveries (44 min) + 6 min Z2 transition (50 min total) | [cooldown] 10 min spin down below 130W | [context] Tuesday quality session. No openers — a proper training workout."
    },
    "2026-12-02": {
        "name": "🏁 ECRO R1 — Greatest London Loop (Workout: Race + Z2 Extension)",
        "type": "Race",
        "tss": 85.0,
        "duration_minutes": 75,
        "notes": "[warmup] 15 min progressive warm-up building to 220W with 2x30s revs | [main set] 50 min: 30 min rolling race effort (26.1km, Box Hill threshold 260-285W) + 20 min steady Z2 aerobic riding (185W) | [cooldown] 10 min easy spin below 130W | [context] Wednesday high-intensity workout. ECRO Series 2 Round 1. Punchy London effort + post-race base volume. | [race link] https://ecro.app/rider/races/4b4bOYey92rfzGPl1OXI"
    },
    "2026-12-03": {
        "name": "Zone 2 Aerobic Base Ride",
        "type": "planned",
        "tss": 50.0,
        "duration_minutes": 60,
        "notes": "[warmup] 5 min easy spin 140-160W | [main set] 50 min steady Z2 aerobic endurance (180-200W, 90 rpm) | [cooldown] 5 min easy spin below 130W | [context] Thursday aerobic maintenance. Solid steady base riding."
    },
    "2026-12-04": {
        "name": "Aerobic Base Spin — Active Flush",
        "type": "planned",
        "tss": 35.0,
        "duration_minutes": 45,
        "notes": "[warmup] 5 min easy spin below 140W | [main set] 35 min steady Z1-Z2 spin (150-175W, 90-95 rpm) | [cooldown] 5 min easy spin below 130W | [context] Friday base spin. Aerobic capillary stimulus without fatigue."
    },
    "2026-12-05": {
        "name": "🏁 ECRO R2 — Better Lap Than Never (Workout: Lap Race + Z2 Base)",
        "type": "Race",
        "tss": 95.0,
        "duration_minutes": 85,
        "notes": "[warmup] 15 min progressive warm-up 150-210W with 3x20s openers | [main set] 60 min: 40 min fast lap race effort (sweet spot drafting + sprint surges) + 20 min steady Z2 aerobic endurance (185W) | [cooldown] 10 min easy spin below 130W | [context] Saturday high-intensity workout. High-speed circuit racing followed by 20m of steady base miles. | [race link] https://ecro.app/rider/races/8QYHNbFaCcZtXIw2VeEz"
    },
    "2026-12-06": {
        "name": "Long Aerobic Base Endurance Ride",
        "type": "planned",
        "tss": 120.0,
        "duration_minutes": 130,
        "notes": "[warmup] 10 min easy spin building 150-180W | [main set] 110 min steady Z2 aerobic endurance (185-205W, ~68-74% FTP, 90 rpm) | [cooldown] 10 min spin down below 140W | [context] Sunday cornerstone endurance ride. Pure mitochondrial development and metabolic durability."
    },
    "2026-12-07": {
        "name": "Rest / Off",
        "type": "planned",
        "tss": 0.0,
        "duration_minutes": 0,
        "notes": "Mandatory Monday rest day. Full recovery after a 455 TSS training week."
    },
    "2026-12-08": {
        "name": "Aerobic Tempo & Sweet Spot — 2x20 min",
        "type": "planned",
        "tss": 75.0,
        "duration_minutes": 70,
        "notes": "[warmup] 10 min build 140-190W | [main set] 50 min: 2x20 min sweet spot / high tempo (225-240W, 90 rpm) with 5 min Z1 recovery (45 min) + 5 min Z2 bridge | [cooldown] 10 min easy spin below 130W | [context] Tuesday quality session. Sustained sweet spot volume."
    },
    "2026-12-09": {
        "name": "🏁 ECRO R3 ITT — Wandering Flats (Workout: Threshold ITT + Z2 Base)",
        "type": "Race",
        "tss": 80.0,
        "duration_minutes": 75,
        "notes": "[warmup] 15 min progressive warm-up 150-220W with 2x30s revs | [main set] 50 min: 25 min flat ITT effort (25.2km holding 260-278W steady pace) + 25 min steady Z2 endurance ride (185W) | [cooldown] 10 min easy spin below 130W | [context] Wednesday high-intensity workout. Benchmark ITT performance against Nov 11, followed by 25m of Z2 base. | [race link] https://ecro.app/rider/races/NgGhzNEVwmyLjzTrPLQm"
    },
    "2026-12-10": {
        "name": "Zone 2 Aerobic Base Ride",
        "type": "planned",
        "tss": 50.0,
        "duration_minutes": 60,
        "notes": "[warmup] 5 min easy spin 140-160W | [main set] 50 min steady Z2 aerobic endurance (180-200W, 92 rpm) | [cooldown] 5 min easy spin below 130W | [context] Thursday aerobic maintenance. Steady miles."
    },
    "2026-12-11": {
        "name": "Aerobic Base Spin — Active Flush",
        "type": "planned",
        "tss": 35.0,
        "duration_minutes": 45,
        "notes": "[warmup] 5 min easy spin below 140W | [main set] 35 min steady Z1-Z2 spin (150-175W, 90 rpm) | [cooldown] 5 min easy spin below 130W | [context] Friday base spin."
    },
    "2026-12-12": {
        "name": "🏁 ECRO R4 — Island Interlude (Workout: Rolling Race + Z2 Extension)",
        "type": "Race",
        "tss": 105.0,
        "duration_minutes": 95,
        "notes": "[warmup] 15 min build 150-210W with 3x20s openers | [main set] 70 min: 50 min punchy rolling race effort (peloton draft + threshold hill surges 230-280W) + 20 min steady Z2 endurance ride (185W) | [cooldown] 10 min easy spin below 130W | [context] Saturday high-intensity workout. Dynamic island race + immediate post-race aerobic volume. | [race link] https://ecro.app/rider/races/OVyNRU19Noc8myTdX7UK"
    },
    "2026-12-13": {
        "name": "Long Aerobic Base Endurance Ride",
        "type": "planned",
        "tss": 125.0,
        "duration_minutes": 135,
        "notes": "[warmup] 10 min easy spin building 150-180W | [main set] 115 min steady Z2 aerobic endurance (185-205W, smooth 90 rpm cadence) | [cooldown] 10 min spin down below 140W | [context] Sunday long base ride. Aerobic durability and fat oxidation."
    },
    "2026-12-14": {
        "name": "Rest / Off",
        "type": "planned",
        "tss": 0.0,
        "duration_minutes": 0,
        "notes": "Mandatory Monday rest day. Absorbing another big 470 TSS week."
    },
    "2026-12-15": {
        "name": "Sweet Spot Over-Unders — 3x10 min",
        "type": "planned",
        "tss": 75.0,
        "duration_minutes": 70,
        "notes": "[warmup] 10 min build 140-190W | [main set] 50 min: 3x10 min over-unders (2 min at 235W sweet spot / 1 min at 285W threshold) with 3 min recoveries (36 min) + 14 min Z2 aerobic bridge | [cooldown] 10 min easy spin below 130W | [context] Tuesday quality session. Lactate shuttling and muscular endurance."
    },
    "2026-12-16": {
        "name": "🏁 ECRO R5 — Molten Momentum (Workout: Fast Sprint + Z2 Base)",
        "type": "Race",
        "tss": 75.0,
        "duration_minutes": 65,
        "notes": "[warmup] 15 min progressive warm-up 150-220W | [main set] 40 min: 20 min high-intensity volcanic sprint race (22.8km, aggressive pace line) + 20 min steady Z2 aerobic ride (185W) | [cooldown] 10 min easy spin below 130W | [context] Wednesday high-intensity workout. Short, explosive race followed by 20m of steady base miles. | [race link] https://ecro.app/rider/races/Uy28cyFJi6SGM1fBx6Xn"
    },
    "2026-12-17": {
        "name": "Zone 2 Aerobic Base Ride",
        "type": "planned",
        "tss": 50.0,
        "duration_minutes": 60,
        "notes": "[warmup] 5 min easy spin 140-160W | [main set] 50 min steady Z2 aerobic endurance (180-200W, 90 rpm) | [cooldown] 5 min easy spin below 130W | [context] Thursday aerobic maintenance."
    },
    "2026-12-18": {
        "name": "Aerobic Base Spin — Active Flush",
        "type": "planned",
        "tss": 35.0,
        "duration_minutes": 45,
        "notes": "[warmup] 5 min easy spin 130-150W | [main set] 35 min steady Z1-Z2 spin (150-175W, 90 rpm) | [cooldown] 5 min spin down below 130W | [context] Friday base spin before the Series 2 Queen Stage."
    },
    "2026-12-19": {
        "name": "🏁 ECRO R6 — Watt Goes Up Must Come Down (Workout: Queen Stage + Z2)",
        "type": "Race",
        "tss": 140.0,
        "duration_minutes": 130,
        "notes": "[warmup] 15 min progressive warm-up building 150-220W with 3x30s revs | [main set] 105 min: 85 min Queen Stage climbing race (62.5km / 775m climb, sustained sweet spot & threshold climbing 235-275W) + 20 min steady Z2 spin (180W) | [cooldown] 10 min easy spin below 130W | [context] Saturday high-intensity workout. Series 2 Finale. Massive climbing day. | [race link] https://ecro.app/rider/races/SvfnBxJXlkqusOI94ZXO"
    },
    "2026-12-20": {
        "name": "Aerobic Flush & Endurance Ride",
        "type": "planned",
        "tss": 70.0,
        "duration_minutes": 90,
        "notes": "[warmup] 10 min easy spin 130-150W | [main set] 70 min gentle Z2 aerobic spin (165-190W, 92 rpm) | [cooldown] 10 min easy spin below 130W | [context] Sunday endurance flush after yesterday's big 775m climbing stage."
    },

    # ─── HOLIDAY MAINTENANCE & BASE VOLUME (DEC 21 - JAN 5) ───
    "2026-12-21": {
        "name": "Rest / Off",
        "type": "planned",
        "tss": 0.0,
        "duration_minutes": 0,
        "notes": "Mandatory Monday rest day. Starting the holiday training block."
    },
    "2026-12-22": {
        "name": "Aerobic Base Tempo Ride",
        "type": "planned",
        "tss": 65.0,
        "duration_minutes": 70,
        "notes": "[warmup] 10 min progressive warm-up 140-180W | [main set] 50 min steady Z2-Z3 aerobic tempo (190-215W, smooth cadence 90 rpm) | [cooldown] 10 min easy spin below 140W | [context] Aerobic tempo miles. Clean power output building stamina."
    },
    "2026-12-23": {
        "name": "Sweet Spot Intervals — 3x12 min",
        "type": "planned",
        "tss": 75.0,
        "duration_minutes": 70,
        "notes": "[warmup] 10 min build 150-200W with 2x30s revs | [main set] 50 min structured set: 3x12 min sweet spot (235-245W, ~88% FTP) with 4 min recoveries (44 min) + 6 min Z2 transition (50 min total) | [cooldown] 10 min spin down below 130W | [context] Sweet spot workout before Christmas."
    },
    "2026-12-24": {
        "name": "Christmas Eve Aerobic Spin",
        "type": "planned",
        "tss": 35.0,
        "duration_minutes": 45,
        "notes": "[warmup] 5 min easy spin below 130W | [main set] 35 min gentle Z1-Z2 spin (140-165W, 90 rpm) | [cooldown] 5 min easy spin below 120W | [context] Holiday easy spin to stay loose."
    },
    "2026-12-25": {
        "name": "Rest / Off — Merry Christmas 🎄",
        "type": "planned",
        "tss": 0.0,
        "duration_minutes": 0,
        "notes": "Merry Christmas! Enjoy holiday food, family, and full recovery."
    },
    "2026-12-26": {
        "name": "Boxing Day Long Aerobic Endurance",
        "type": "planned",
        "tss": 110.0,
        "duration_minutes": 120,
        "notes": "[warmup] 10 min build 150-180W | [main set] 100 min steady Z2 aerobic endurance (185-205W, steady 90 rpm) | [cooldown] 10 min spin down below 140W | [context] Boxing Day base miles. Steady calorie burn and aerobic building."
    },
    "2026-12-27": {
        "name": "Aerobic Base Ride",
        "type": "planned",
        "tss": 65.0,
        "duration_minutes": 75,
        "notes": "[warmup] 10 min build 140-175W | [main set] 55 min steady Z2 aerobic riding (175-195W, 90 rpm) | [cooldown] 10 min easy spin below 130W | [context] Weekend aerobic endurance building."
    },
    "2026-12-28": {
        "name": "Rest / Off",
        "type": "planned",
        "tss": 0.0,
        "duration_minutes": 0,
        "notes": "Monday rest day. Absorbing weekend volume."
    },
    "2026-12-29": {
        "name": "Zone 2 Steady Endurance",
        "type": "planned",
        "tss": 65.0,
        "duration_minutes": 75,
        "notes": "[warmup] 10 min build 140-180W | [main set] 55 min Z2 endurance (180-205W, smooth cadence 90 rpm) | [cooldown] 10 min easy spin below 130W | [context] Aerobic foundation work."
    },
    "2026-12-30": {
        "name": "Sweet Spot Sustained — 2x20 min",
        "type": "planned",
        "tss": 80.0,
        "duration_minutes": 75,
        "notes": "[warmup] 10 min progressive warm-up 150-200W | [main set] 55 min: 2x20 min sweet spot (235-245W, ~88% FTP) with 5 min recovery at 130W (45 min) + 10 min Z2 bridge | [cooldown] 10 min spin down below 130W | [context] Year-end threshold development session."
    },
    "2026-12-31": {
        "name": "New Year's Eve Aerobic Spin",
        "type": "planned",
        "tss": 35.0,
        "duration_minutes": 45,
        "notes": "[warmup] 5 min easy spin below 130W | [main set] 35 min gentle Z1-Z2 spin (140-165W, 90 rpm) | [cooldown] 5 min easy spin below 130W | [context] Closing out 2026 with a solid base spin."
    },
    "2027-01-01": {
        "name": "Rest / Off — Happy New Year 2027 🎆",
        "type": "planned",
        "tss": 0.0,
        "duration_minutes": 0,
        "notes": "Happy New Year! Rest, recharge, and set intentions for 2027."
    },
    "2027-01-02": {
        "name": "New Year Long Aerobic Base Ride",
        "type": "planned",
        "tss": 115.0,
        "duration_minutes": 125,
        "notes": "[warmup] 10 min build 150-180W | [main set] 105 min steady Z2 aerobic endurance (185-205W, 90 rpm) | [cooldown] 10 min spin down below 140W | [context] First long ride of 2027. Aerobic foundation."
    },
    "2027-01-03": {
        "name": "Aerobic Recovery Flush",
        "type": "planned",
        "tss": 50.0,
        "duration_minutes": 60,
        "notes": "[warmup] 5 min easy spin 130-150W | [main set] 50 min gentle Z1-Z2 spin (150-175W, 92 rpm) | [cooldown] 5 min easy spin below 130W | [context] Flushing legs to prepare for the start of ECRO Series 3 next week."
    },
    "2027-01-04": {
        "name": "Rest / Off",
        "type": "planned",
        "tss": 0.0,
        "duration_minutes": 0,
        "notes": "Monday rest day. Preparing mind and body for January Series 3."
    },
    "2027-01-05": {
        "name": "Sweet Spot Intervals — 3x12 min",
        "type": "planned",
        "tss": 75.0,
        "duration_minutes": 70,
        "notes": "[warmup] 10 min easy spin 140-180W | [main set] 50 min: 3x12 min sweet spot (235-245W, 88% FTP) with 4 min recoveries (44 min) + 6 min Z2 bridge | [cooldown] 10 min spin down below 130W | [context] Tuesday quality session. Sustained sweet spot volume."
    },

    # ─── JANUARY 2027: ECRO RACE SERIES 3 (SWEET SPOT BUILD & FINALE) ───
    "2027-01-06": {
        "name": "🏁 ECRO R1 ITT — Wandering Flats (Workout: Threshold ITT + Z2)",
        "type": "Race",
        "tss": 80.0,
        "duration_minutes": 75,
        "notes": "[warmup] 15 min progressive warm-up 150-220W with 2x30s revs | [main set] 50 min: 25 min flat ITT effort (25.2km, 260-278W steady pacing) + 25 min steady Z2 aerobic endurance (185W) | [cooldown] 10 min easy spin below 130W | [context] Wednesday high-intensity workout. Third time on Wandering Flats. Go for your PR split, then bank 25m base. | [race link] https://ecro.app/rider/races/szgt96O47VeDUKeOgigD"
    },
    "2027-01-07": {
        "name": "Zone 2 Aerobic Base Ride",
        "type": "planned",
        "tss": 50.0,
        "duration_minutes": 60,
        "notes": "[warmup] 5 min easy spin below 130W | [main set] 50 min steady Z2 aerobic riding (180-200W, 92 rpm) | [cooldown] 5 min easy spin below 120W | [context] Thursday aerobic base ride."
    },
    "2027-01-08": {
        "name": "Aerobic Base Spin — Active Flush",
        "type": "planned",
        "tss": 35.0,
        "duration_minutes": 45,
        "notes": "[warmup] 5 min easy spin 140-160W | [main set] 35 min steady Z1-Z2 spin (150-175W, 90 rpm) | [cooldown] 5 min easy spin below 130W | [context] Friday base spin."
    },
    "2027-01-09": {
        "name": "🏁 ECRO R2 — 9 Lightning Laps (Workout: Criterium + Z2 Base)",
        "type": "Race",
        "tss": 90.0,
        "duration_minutes": 80,
        "notes": "[warmup] 15 min progressive warm-up 150-210W with 3x20s sprint openers | [main set] 55 min: 30 min high-cadence criterium race effort (tight pack draft & punchy sprint corners) + 25 min steady Z2 aerobic endurance (185W) | [cooldown] 10 min easy spin below 130W | [context] Saturday high-intensity workout. Fast 9-lap crit followed by 25m of endurance miles. | [race link] https://ecro.app/rider/races/hNeswdcY95AYMNNW7fyY"
    },
    "2027-01-10": {
        "name": "Long Aerobic Base Endurance Ride",
        "type": "planned",
        "tss": 120.0,
        "duration_minutes": 130,
        "notes": "[warmup] 10 min easy spin building 150-180W | [main set] 110 min steady Z2 aerobic endurance (185-205W, 90 rpm) | [cooldown] 10 min spin down below 140W | [context] Sunday long aerobic endurance ride. Cornerstone aerobic volume."
    },
    "2027-01-11": {
        "name": "Rest / Off",
        "type": "planned",
        "tss": 0.0,
        "duration_minutes": 0,
        "notes": "Mandatory Monday rest day. Absorbing another big 450 TSS week."
    },
    "2027-01-12": {
        "name": "Threshold & Sweet Spot Intervals — 4x8 min",
        "type": "planned",
        "tss": 75.0,
        "duration_minutes": 70,
        "notes": "[warmup] 10 min build 140-180W | [main set] 50 min: 4x8 min at threshold (255-265W, 90 rpm) with 3 min recoveries (41 min) + 9 min Z2 bridge | [cooldown] 10 min easy spin below 130W | [context] Tuesday quality session. High threshold capacity."
    },
    "2027-01-13": {
        "name": "🏁 ECRO R3 — Miles of Isles (Workout: Rolling Race + Z2 Extension)",
        "type": "Race",
        "tss": 95.0,
        "duration_minutes": 85,
        "notes": "[warmup] 15 min progressive warm-up building 150-210W | [main set] 60 min: 40 min rolling race effort (pack draft with rolling hill climbs 230-275W) + 20 min steady Z2 endurance ride (185W) | [cooldown] 10 min easy spin below 130W | [context] Wednesday high-intensity workout. Dynamic rolling island terrain + post-race base volume. | [race link] https://ecro.app/rider/races/soXKQ7IuwxQJ75EzbwZ3"
    },
    "2027-01-14": {
        "name": "Zone 2 Aerobic Base Ride",
        "type": "planned",
        "tss": 50.0,
        "duration_minutes": 60,
        "notes": "[warmup] 5 min easy spin below 130W | [main set] 50 min steady Z2 aerobic riding (180-200W, 90-95 rpm) | [cooldown] 5 min easy spin below 120W | [context] Thursday aerobic base ride."
    },
    "2027-01-15": {
        "name": "Aerobic Base Spin — Active Flush",
        "type": "planned",
        "tss": 35.0,
        "duration_minutes": 45,
        "notes": "[warmup] 5 min easy spin 140-160W | [main set] 35 min steady Z1-Z2 spin (150-175W, 90 rpm) | [cooldown] 5 min easy spin below 130W | [context] Friday base spin."
    },
    "2027-01-16": {
        "name": "🏁 ECRO R4 — Out And Back Again (Workout: Pack Race + Z2 Base)",
        "type": "Race",
        "tss": 110.0,
        "duration_minutes": 100,
        "notes": "[warmup] 15 min progressive warm-up 150-210W with 3x20s openers | [main set] 75 min: 55 min rolling race effort (42.2km, sweet spot & threshold pack surges 230-280W) + 20 min steady Z2 endurance spin (185W) | [cooldown] 10 min easy spin below 130W | [context] Saturday high-intensity workout. Second running of this classic route + endurance extension. | [race link] https://ecro.app/rider/races/lLmAvIJiR84zeSKMp4Vk"
    },
    "2027-01-17": {
        "name": "Long Aerobic Base Endurance Ride",
        "type": "planned",
        "tss": 120.0,
        "duration_minutes": 130,
        "notes": "[warmup] 10 min build 140-175W | [main set] 110 min steady Z2 aerobic endurance (185-205W, 90 rpm) | [cooldown] 10 min easy spin below 130W | [context] Sunday long aerobic endurance ride."
    },
    "2027-01-18": {
        "name": "Rest / Off",
        "type": "planned",
        "tss": 0.0,
        "duration_minutes": 0,
        "notes": "Mandatory Monday rest day. Final championship race week."
    },
    "2027-01-19": {
        "name": "Sweet Spot Intervals — 3x10 min",
        "type": "planned",
        "tss": 70.0,
        "duration_minutes": 65,
        "notes": "[warmup] 10 min build 140-180W | [main set] 45 min: 3x10 min sweet spot (235-245W, 90 rpm) with 3 min recoveries (36 min) + 9 min Z2 bridge | [cooldown] 10 min easy spin below 130W | [context] Tuesday quality session. Clean power output."
    },
    "2027-01-20": {
        "name": "🏁 ECRO R5 — Hell of the North (Workout: Cobblestones + Z2 Base)",
        "type": "Race",
        "tss": 75.0,
        "duration_minutes": 65,
        "notes": "[warmup] 15 min progressive warm-up 150-220W with 2 fast spin-ups | [main set] 40 min: 20 min flat-out cobblestone sprint race (20.2km, high-torque bursts) + 20 min steady Z2 aerobic riding (180-200W) | [cooldown] 10 min easy spin below 130W | [context] Wednesday high-intensity workout. Short, brutal cobblestone race + post-race base miles. | [race link] https://ecro.app/rider/races/sp3OUJlKZldgho4Ta1i7"
    },
    "2027-01-21": {
        "name": "Zone 2 Aerobic Base Ride",
        "type": "planned",
        "tss": 50.0,
        "duration_minutes": 60,
        "notes": "[warmup] 5 min easy spin below 130W | [main set] 50 min steady Z2 aerobic riding (180-200W, 90 rpm) | [cooldown] 5 min easy spin below 120W | [context] Thursday aerobic base ride."
    },
    "2027-01-22": {
        "name": "Aerobic Base Spin — Active Flush",
        "type": "planned",
        "tss": 35.0,
        "duration_minutes": 45,
        "notes": "[warmup] 5 min easy spin 130-150W | [main set] 35 min gentle Z1-Z2 spin (150-175W, 90 rpm) | [cooldown] 5 min easy spin below 130W | [context] Friday base spin before the Series Grand Finale."
    },
    "2027-01-23": {
        "name": "🏁 ECRO R6 — Peak Performance (Workout: Finale Mountain Stage + Z2)",
        "type": "Race",
        "tss": 135.0,
        "duration_minutes": 115,
        "notes": "[warmup] 15 min progressive warm-up 150-220W with 3x30s revs | [main set] 90 min: 70 min Series Finale mountain stage (46.8km / 726m climb, all-out sweet spot and threshold climbing 240-280W) + 20 min steady Z2 spin (180W) | [cooldown] 10 min easy spin below 130W | [context] Saturday high-intensity workout. Series 3 Grand Finale. Empty the tank on the final climb! | [race link] https://ecro.app/rider/races/5ol7vQXmoMedyuN8i2pS"
    },
    "2027-01-24": {
        "name": "Series Wrap-Up & Active Recovery Spin",
        "type": "planned",
        "tss": 30.0,
        "duration_minutes": 45,
        "notes": "[warmup] 5 min easy spin 130-150W | [main set] 35 min gentle Z1 spin (130-150W, 90 rpm) to celebrate completing the 18-race series | [cooldown] 5 min easy spin below 120W | [context] Season wrap-up recovery spin. Congratulations on completing 18 ECRO virtual races and conquering Mountain Quest!"
    }
}

def main():
    print(f"Validating {len(PLAN)} workouts...")
    errors = 0
    for date, w in sorted(PLAN.items()):
        dur = w["duration_minutes"]
        notes = w["notes"]
        if not parse_and_validate_durations(dur, notes):
            errors += 1
            
    if errors > 0:
        print(f"FAILED validation with {errors} errors. Aborting.")
        sys.exit(1)
        
    print("All workouts passed duration and format validation!")
    
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    
    # 1. Update workouts in training.db
    print("Removing old planned workouts from 2026-11-11 through 2027-01-24...")
    cur.execute("DELETE FROM workouts WHERE date >= '2026-11-11' AND date <= '2027-01-24'")
    
    print("Inserting 75 high-volume offseason workouts...")
    for date, w in sorted(PLAN.items()):
        cur.execute(
            "INSERT INTO workouts (date, type, name, tss, duration_minutes, notes) VALUES (?, ?, ?, ?, ?, ?)",
            (date, w.get("type", "planned"), w["name"], w["tss"], w["duration_minutes"], w["notes"])
        )
    
    # 2. Update phases table
    cur.execute("DELETE FROM phases WHERE start_date >= '2026-10-26'")
    new_phases = [
        ("2026-10-26", "2026-11-22", "Build"), # Mountain Quest & ECRO Series 1 Prep
        ("2026-11-23", "2026-12-20", "Build"), # Offseason Aerobic & Sweet Spot Build 1
        ("2026-12-21", "2027-01-03", "Base"),  # Holiday Aerobic Base
        ("2027-01-04", "2027-01-24", "Build"), # Offseason Aerobic & Sweet Spot Build 2
    ]
    for start, end, name in new_phases:
        cur.execute("INSERT INTO phases (start_date, end_date, name) VALUES (?, ?, ?)", (start, end, name))
        
    # 3. Add coach memory entries
    cur.execute("DELETE FROM coach_memory WHERE content LIKE '%Virtual races%'")
    cur.execute("INSERT INTO coach_memory (category, content, active, created_at) VALUES (?, ?, 1, datetime('now'))",
                ("rule", "Virtual races (Zwift/ECRO) are treated strictly as high-intensity interval workouts, NOT as target events. Do not program pre-race tapers, openers, or delicate race-week rest days. Surrounding days maintain full aerobic base and sweet spot volume (450-500 TSS/week) to maintain and build fitness (CTL 60-68) through the offseason."))

    conn.commit()
    conn.close()
    print("Database update successful!")

    # 4. Trigger write_snapshot in server
    try:
        import server
        server.write_snapshot()
        print("training_snapshot.json updated successfully!")
    except Exception as e:
        print(f"Snapshot update error: {e}")

if __name__ == "__main__":
    main()
