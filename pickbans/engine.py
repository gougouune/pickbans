"""The live brain: scores every champion for your role and fills the rec categories.

Pure functions, no I/O — recomputed from scratch on every draft change (fast: ~170 champs).
"""
from . import marks
from .pack import DDRAGON, ROLES

TIER_VALUE = {"S": 1.0, "A": 0.8, "B": 0.6, "C": 0.4, "D": 0.25}
GRADES = [(0.76, "S"), (0.66, "A"), (0.56, "B"), (0.46, "C"), (0.0, "D")]

# What a full team wants. trait -> (label, target total for 5 champions)
NEEDS = [
    ("EN", "Engage", 5),
    ("FR", "Frontline", 5),
    ("PE", "Peel", 4),
    ("CC", "Crowd control", 8),
    ("SU", "Heals / shields", 2),
    ("WC", "Waveclear", 5),
]

WEIGHTS = {"comfort": 0.30, "meta": 0.20, "team": 0.20, "enemy": 0.15, "lane": 0.15}
# once your lane opponent is known, the matchup matters more
WEIGHTS_OPP = {"comfort": 0.27, "meta": 0.16, "team": 0.17, "enemy": 0.15, "lane": 0.25}


# laning favors early champs a little
_EARLY = {"E": 1, "M": 0, "L": -1}
# OP.GG tiers: 1 = OP … 5 = weak
_TIER_LETTER = {0: "S", 1: "S", 2: "A", 3: "B", 4: "C", 5: "D"}


RECS = 10   # picks and bans: the list is always this long


def grade(score):
    return next(g for t, g in GRADES if score >= t)


class Engine:
    def __init__(self, pack):
        self.pack = pack
        self.champs = pack["champions"]
        self.key_to_id = {c["key"]: cid for cid, c in self.champs.items()}

    # ---------- helpers ----------
    def t(self, cid, trait):
        return self.champs.get(cid, {}).get("traits", {}).get(trait, 0)

    def stat(self, cid, role):
        """Real lane stats (win/pick/ban rate, tier, rank) when the pack has them."""
        return self.pack.get("stats", {}).get(role, {}).get(cid)

    def tier(self, cid, role):
        c = self.champs.get(cid, {})
        if self.pack.get("stats"):
            s = self.stat(cid, role)
            if s:
                return _TIER_LETTER.get(s["tier"], "C")
            return "C" if role in c.get("positions", []) else "D"
        if role not in c.get("positions", []):
            return "D"
        return self.pack["meta"].get(role, {}).get(cid, "B")

    def role_ok(self, cid, role, profile):
        st = self.stat(cid, role)
        return (role in self.champs[cid]["positions"] or bool(st and st["rr"] >= 0.1)
                or profile.played_in(cid, role) >= 2)

    def role_rate(self, cid, role):
        """How likely this champion is in this lane (0..1) — stats first, knowledge base as fallback."""
        s = self.stat(cid, role)
        if s:
            return max(0.05, s["rr"] * min(1.0, s["pr"] * 20 + 0.2))
        pos = self.champs.get(cid, {}).get("positions", [])
        return (0.5, 0.2, 0.08)[pos.index(role)] if role in pos[:3] else 0.0

    def _table(self, key, role, a, b):
        table = self.pack.get(key, {}).get(role, {})
        if b in table.get(a, {}):
            games, wins = table[a][b]
            return games, wins
        if a in table.get(b, {}):
            games, wins = table[b][a]
            return games, games - wins
        return None

    def pair(self, role, a, b):
        """(win rate of a vs b in that lane, games) from real stats, or None.
        Base = the full table (Emerald+), shrunk toward 50% on small samples. When the pack also has a
        head-to-head at the target rank (Gold), it pulls the number toward what happens at that rank."""
        base = self._table("matchups", role, a, b)
        rank = self._table("matchups_rank", role, a, b)
        if base and base[0] >= 30:
            wr, games = (base[1] + 100) / (base[0] + 200), base[0]
        elif rank:
            wr, games = 0.5, 0
        else:
            return None
        if rank:
            wr = (rank[1] + wr * 150) / (rank[0] + 150)
            games += rank[0]
        return wr, games

    def totals(self, ids, hovers=()):
        tot = {}
        for cid, w in [(c, 1.0) for c in ids] + [(c, 0.6) for c in hovers]:
            for k, v in self.champs.get(cid, {}).get("traits", {}).items():
                tot[k] = tot.get(k, 0) + v * w
        return tot

    # ---------- team analysis ----------
    def missing(self, ally_ids, hovers=()):
        tot = self.totals(ally_ids, hovers)
        filled = len(ally_ids) + 0.6 * len(hovers)
        out = []
        for trait, label, target in NEEDS:
            have = tot.get(trait, 0)
            out.append({"trait": trait, "label": label, "have": round(have, 1), "target": target,
                        "ratio": round(min(1.0, have / target), 2)})
        for m in out:
            m["missing"] = filled >= 1 and m["ratio"] < 0.5
        dmg = self.damage_mix(list(ally_ids) + list(hovers))
        if filled >= 2 and dmg["AP"] == 0:
            out.append({"trait": "AP", "label": "Magic damage", "have": 0, "target": 1, "ratio": 0, "missing": True})
        if filled >= 2 and dmg["AD"] == 0:
            out.append({"trait": "AD", "label": "Physical damage", "have": 0, "target": 1, "ratio": 0, "missing": True})
        return out

    def damage_mix(self, ids):
        mix = {"AD": 0.0, "AP": 0.0}
        for cid in ids:
            d = self.champs.get(cid, {}).get("dmg", "AD")
            if d == "MIX":
                mix["AD"] += 0.5
                mix["AP"] += 0.5
            else:
                mix[d] += 1
        return mix

    def enemy_profile(self, enemy_ids):
        tot = self.totals(enemy_ids)
        n = len(enemy_ids)
        tanks = sum(1 for c in enemy_ids if self.t(c, "FR") >= 3)
        melee = sum(1 for c in enemy_ids if self.champs.get(c, {}).get("range") == "M")
        tags = []
        if tanks >= 3:
            tags.append(f"{tanks} tanks")
        if tot.get("DI", 0) + tot.get("BU", 0) * 0.5 >= 8:
            tags.append("Heavy dive / burst")
        if tot.get("PO", 0) >= 6:
            tags.append("Poke")
        if tot.get("EN", 0) >= 7:
            tags.append("Lots of engage")
        if tot.get("SU", 0) >= 4:
            tags.append("Lots of heals")
        if n >= 3 and tot.get("CC", 0) <= 3:
            tags.append("Low CC")
        if n >= 4 and tot.get("FR", 0) <= 3:
            tags.append("Squishy")
        dmg = self.damage_mix(enemy_ids)
        if n >= 3 and dmg["AP"] <= 0.5:
            tags.append("Almost all AD")
        if n >= 3 and dmg["AD"] <= 0.5:
            tags.append("Almost all AP")
        return {"tot": tot, "n": n, "tanks": tanks, "melee": melee, "tags": tags}

    # ---------- scoring ----------
    def team_fit(self, cid, ally_ids, hovers):
        if not ally_ids and not hovers:
            return 0.5, None
        tot = self.totals(ally_ids, hovers)
        gain = 0.0
        best_label, best_gain = None, 0
        for trait, label, target in NEEDS:
            gap = max(0.0, target - tot.get(trait, 0))
            g = min(gap, self.t(cid, trait))
            gain += g
            if g > best_gain:
                best_label, best_gain = label, g
        dmg = self.damage_mix(ally_ids)
        mine = self.champs[cid]["dmg"]
        if len(ally_ids) >= 2:
            if dmg["AP"] == 0 and mine in ("AP", "MIX"):
                gain += 2
                best_label = best_label or "Magic damage"
            if dmg["AD"] == 0 and mine in ("AD", "MIX"):
                gain += 2
                best_label = best_label or "Physical damage"
        score = min(1.0, 0.25 + gain / 7)
        return score, (best_label if best_gain >= 2 or best_label in ("Magic damage", "Physical damage") else None)

    def vs_enemy(self, cid, ep):
        if ep["n"] == 0:
            return 0.5, None
        t = lambda k: self.t(cid, k)
        tot = ep["tot"]
        s, why = 0.0, []
        if ep["tanks"] >= 2:
            s += 0.07 * t("TS") * (ep["tanks"] - 1)
            if t("TS") >= 2:
                why.append((0.07 * t("TS") * (ep["tanks"] - 1), f"Shreds tanks — they have {ep['tanks']}"))
        dive = tot.get("DI", 0) + tot.get("BU", 0) * 0.5
        if dive >= 6:
            s += 0.05 * (t("PE") + t("FR"))
            if self.champs[cid]["range"] == "R" and t("MO") <= 1 and t("PE") == 0:
                s -= 0.12
            if t("PE") >= 2:
                why.append((0.05 * t("PE"), "Peel vs their divers"))
        if tot.get("PO", 0) >= 5:
            s += 0.05 * (t("EN") + t("SU"))
            if t("EN") >= 2:
                why.append((0.1, "Engage beats their poke"))
        if tot.get("EN", 0) >= 6:
            s += 0.05 * t("PE")
        if ep["n"] >= 3 and tot.get("FR", 0) <= 3:
            s += 0.05 * (t("BU") + t("PI") + t("DI")) / 1.5
            if t("BU") + t("PI") >= 4:
                why.append((0.1, "Their team is squishy"))
        if ep["n"] >= 3 and tot.get("CC", 0) <= 3 and t("DP") >= 3:
            s += 0.1
            why.append((0.1, "They have little CC to stop you"))
        why.sort(key=lambda x: -x[0])
        return max(0.0, min(1.0, 0.5 + s)), (why[0][1] if why else None)

    def lane(self, cid, opp, profile, role=None):
        if not opp or cid not in self.champs:
            return 0.5, None
        c, o = self.champs[cid], self.champs.get(opp, {})
        s, why = 0.0, None
        role = role or c["positions"][0]
        real = self.pair(role, cid, opp)
        if real:  # real head-to-head win rate beats anything hand-written
            wr, games = real
            s += max(-0.42, min(0.42, (wr - 0.5) * 7))
            if wr >= 0.52:
                why = f"Wins {round(wr * 100)}% vs {o.get('name', opp)}"
            elif wr <= 0.48:
                why = f"Only {round(wr * 100)}% vs {o.get('name', opp)}"
        else:
            if cid in o.get("weak_vs", []):
                s += 0.25
                why = f"Counters {o.get('name', opp)}"
            if opp in c.get("weak_vs", []):
                s -= 0.25
                why = f"Hard matchup vs {o.get('name', opp)}"
            if role in ("TOP", "MIDDLE") and c["range"] != o.get("range"):
                s += 0.08 if c["range"] == "R" else -0.08
            if role != "JUNGLE":
                s += 0.05 * (_EARLY.get(c["scaling"], 0) - _EARLY.get(o.get("scaling"), 0))
        w, g = profile.matchup(cid, opp)
        if g >= 2:
            s += (w / g - 0.5) * 0.4
            if w / g >= 0.6:
                why = why or f"You win this matchup ({w}/{g})"
        return max(0.0, min(1.0, 0.5 + s)), why

    def duo(self, cid, role, other):
        """Bot lane is a 2v2: how `cid` (your support or ADC) does against the enemy's OTHER bot laner.
        OP.GG only has same-lane tables, so this uses champion traits + the hand-written counter lists."""
        c, o = self.champs[cid], self.champs.get(other, {})
        t = lambda k: c["traits"].get(k, 0)
        ot = o.get("traits", {})
        s, why = 0.0, None
        name = o.get("name", other)
        if role == "UTILITY":  # you're the support, `other` is their ADC
            if o.get("scaling") == "E":  # lane bully ADC: you need to protect your ADC / sustain
                s += 0.04 * t("PE") + 0.03 * t("SU") + 0.02 * t("EN")
                if t("PE") >= 2 or t("SU") >= 2:
                    why = f"Holds up vs {name}'s early pressure"
            if ot.get("MO", 0) <= 1:  # immobile ADC: hooks and engage land
                s += 0.04 * t("PI") + 0.03 * t("EN")
                if t("PI") >= 2 or t("EN") >= 3:
                    why = why or f"Catches {name} (no escape)"
            else:  # mobile ADC dodges hooks
                s -= 0.03 * t("PI")
        else:  # you're the ADC, `other` is their support
            if ot.get("EN", 0) >= 3 or ot.get("PI", 0) >= 3:  # engage / hook support
                s += 0.05 * t("MO") - (0.08 if t("MO") == 0 else 0)
                if t("MO") >= 2:
                    why = f"Can dodge {name}'s engage"
                elif t("MO") == 0:
                    why = f"{name} can lock you down easily"
            if ot.get("PO", 0) >= 3:  # poke support: long lanes hurt short-range ADCs
                s += 0.03 * t("PO") + 0.02 * t("WC")
        if cid in o.get("weak_vs", []):
            s += 0.15
            why = f"Good into {name}"
        if other in c.get("weak_vs", []):
            s -= 0.15
            why = f"{name} is a problem for it"
        return max(0.0, min(1.0, 0.5 + s)), why

    def lane_total(self, cid, ctx):
        """Lane score vs your direct opponent, plus (bot lane) the enemy's other bot laner."""
        parts = []
        if ctx["opp"]:
            parts.append((*self.lane(cid, ctx["opp"], ctx["profile"], ctx["role"]), 0.7))
        if ctx.get("opp2"):
            parts.append((*self.duo(cid, ctx["role"], ctx["opp2"]), 0.3 if ctx["opp"] else 1.0))
        if not parts:
            return 0.5, None
        score = sum(v * w for v, _, w in parts) / sum(w for _, _, w in parts)
        why = next((y for _, y, _ in parts if y), None)
        return score, why

    def score(self, cid, ctx):
        role, profile = ctx["role"], ctx["profile"]
        comfort = profile.comfort(cid)
        tier = self.tier(cid, role)
        meta = TIER_VALUE[tier]
        team, team_why = self.team_fit(cid, ctx["allies"], ctx["hovers"])
        enemy, enemy_why = self.vs_enemy(cid, ctx["ep"])
        lane, lane_why = self.lane_total(cid, ctx)
        parts = {"comfort": comfort, "meta": meta, "team": team, "enemy": enemy, "lane": lane}
        weights = WEIGHTS_OPP if (ctx["opp"] or ctx.get("opp2")) else WEIGHTS
        total = sum(weights[k] * v for k, v in parts.items())
        if self.champs[cid]["difficulty"] >= 3 and comfort < 0.25:
            total -= 0.06
        if ctx["no_profile"]:
            total += 0.04 * (2 - self.champs[cid]["difficulty"])
        mark = marks.get(cid)
        total += marks.BONUS.get(mark, 0)
        reasons = []
        if mark in ("love", "like"):
            reasons.append("You " + mark + " playing it")
        rec = profile.games.get(cid)
        if comfort >= 0.4:
            reasons.append(f"You play it a lot ({rec['games']} recent games)" if rec and rec["games"] >= 3 else "High mastery")
        for w in (lane_why, team_why and f"Adds {team_why.lower()} your team lacks", enemy_why):
            if w:
                reasons.append(w)
        if tier == "S":
            st = self.stat(cid, role)
            reasons.append(f"S tier right now ({round(st['wr'] * 100)}% wins)" if st else "Strong pick in this role")
        elif tier in ("C", "D") and comfort < 0.4:
            reasons.append("Weaker in this role right now")
        wr = profile.winrate(cid)
        if wr is not None and wr >= 0.6:
            reasons.append(f"You win {round(wr * 100)}% on it")
        if ctx["no_profile"] and self.champs[cid]["difficulty"] == 1:
            reasons.append("Easy to learn")
        return {"id": cid, "score": round(total, 3), "grade": grade(total), "parts": {k: round(v, 2) for k, v in parts.items()},
                "lane_why": lane_why,
                "tier": tier, "reasons": reasons[:3]}

    # ---------- the main call ----------
    def recommend(self, draft, profile, pool=None):
        """Recommendations from YOUR pool. pool = pickbans.pool.build(...); detected-only if None."""
        from . import pool as poolmod
        if pool is None:
            pool = poolmod.build(self, profile, {"add": {r: [] for r in ROLES}, "remove": {r: [] for r in ROLES}})
        any_role = not draft.get("my_role")      # Swiftplay & co: nobody is assigned a lane
        role = draft.get("my_role") or profile.main_role() or "MIDDLE"
        allies = [a["champ"] for a in draft["allies"] if a["champ"] and not a["is_me"]]
        hovers = [a["hover"] for a in draft["allies"] if a["hover"] and not a["is_me"]]
        enemies = [e["champ"] for e in draft["enemies"] if e["champ"]]
        opp = next((e["champ"] for e in draft["enemies"] if e["champ"] and e.get("role") == role), None)
        partner_role = {"UTILITY": "BOTTOM", "BOTTOM": "UTILITY"}.get(role)
        opp2 = next((e["champ"] for e in draft["enemies"] if e["champ"] and e.get("role") == partner_role), None) if partner_role else None
        me = next((a for a in draft["allies"] if a["is_me"]), {})
        taken = set(allies) | set(enemies) | set(draft["bans"]) | set(hovers)
        no_profile = not profile.mastery and not profile.games
        ctx = {"role": role, "profile": profile, "allies": allies, "hovers": hovers, "opp": opp, "opp2": opp2,
               "ep": self.enemy_profile(enemies), "no_profile": no_profile}

        if any_role:
            # every champion of your pool, each judged in the lane you play it in (most games / mastery wins)
            best = {}
            for r in ROLES:
                for e in pool["roles"].get(r, []):
                    key = (e["games"], e["mastery"])
                    if e["id"] not in best or key > best[e["id"]][0]:
                        best[e["id"]] = (key, r)
            lane_of = {c: r for c, (_, r) in best.items()}
            mine = sorted(lane_of, key=lambda c: best[c][0], reverse=True)
        else:
            mine = poolmod.ids(pool, role)
            lane_of = {c: role for c in mine}
        available = [c for c in mine if c not in taken and profile.owns(c) and marks.get(c) != "ban"]
        scored = {cid: self.score(cid, dict(ctx, role=lane_of[cid])) for cid in available}
        by = lambda key: sorted(scored.values(), key=key, reverse=True)
        lane_first = lambda r: dict(r, reasons=[r["lane_why"]] + [x for x in r["reasons"] if x != r["lane_why"]][:1]) if r["lane_why"] else r

        picks = by(lambda r: r["score"])[:RECS]
        counter = []
        if opp or opp2:
            counter = [lane_first(r) for r in by(lambda r: r["parts"]["lane"] * 0.7 + r["score"] * 0.3)
                       if r["parts"]["lane"] > 0.55][:3]

        cheese = [] if any_role else self.cheese(role, ctx, taken, draft["bans"], profile)
        bans = [] if any_role else self.ban_recs(role, draft, profile, mine, hovers)
        if len(picks) < RECS:  # always a full list: your pool first, then champions outside it
            lanes = sorted({lane_of[c] for c in mine}, key=ROLES.index) if any_role else [role]
            picks += self.outside_picks(role, dict(ctx, lanes=lanes or list(ROLES)),
                                        taken | {r["id"] for r in cheese + bans}, mine, profile, RECS - len(picks), any_role)

        my_champ = me.get("champ")
        pick_champ = my_champ or me.get("hover")
        ctx_pick = dict(ctx, role=lane_of.get(pick_champ, role))
        return {
            "role": role,
            "any_role": any_role,
            "my_lane": lane_of.get(pick_champ, role),
            "role_guessed": not draft.get("my_role"),
            "opponent": opp,
            "opponents": [o for o in (opp, opp2) if o],
            "pool_size": len(mine),
            "pool_available": len(available),
            "picks": picks,
            "counter": counter,
            "cheese": cheese,
            "bans": bans,
            "missing": self.missing(allies + ([my_champ] if my_champ else []), hovers + ([me.get("hover")] if me.get("hover") else [])),
            "enemy_tags": ctx["ep"]["tags"],
            "my_pick": self.my_pick(pick_champ, opp, ctx_pick) if pick_champ else None,
        }

    def outside_picks(self, role, ctx, skip, mine, profile, n, any_role=False):
        """Champions you DON'T play, to complete the list: good in this draft, close to what you play, not too hard.
        Always listed after your own pool."""
        from .pool import similarity
        my_lanes = ctx.get("lanes") or [role]
        out, seen = [], set(skip) | set(mine)
        # right lane + owned first; only widen if that can't fill the list
        for need_lane, need_owned in ((True, True), (True, False), (False, False)):
            tier = []
            for cid in self.champs:
                if cid in seen or marks.get(cid) == "ban" or (need_owned and not profile.owns(cid)):
                    continue
                lane = next((l for l in my_lanes if self.role_ok(cid, l, profile)), None)
                if need_lane and not lane:
                    continue
                lane = lane or (self.champs[cid]["positions"][0] if any_role else role)
                like, sim = None, 0.0
                for p in mine:
                    v = similarity(self, cid, p)
                    if v > sim:
                        like, sim = p, v
                r = self.score(cid, dict(ctx, role=lane))
                first = (f"Plays like your {self.champs[like]['name']}" if like and sim >= 0.7
                         else "Not in your pool")
                if not profile.owns(cid):
                    first = "You don't own it"
                extra = [x for x in r["reasons"] if not x.startswith("You play") and x != "High mastery"][:1]
                ease = 0.05 * (2 - self.champs[cid]["difficulty"])
                tier.append(dict(r, reasons=[first] + extra, outside=True, rank=r["score"] + sim * 0.25 + ease))
            tier.sort(key=lambda r: -r["rank"])
            out += tier[:n - len(out)]
            seen |= {r["id"] for r in out}
            if len(out) >= n:
                break
        return out

    def cheese(self, role, ctx, taken, bans, profile):
        ep = ctx["ep"]
        tot = ep["tot"]
        out = []
        banned_marksmen = sum(1 for b in bans if "Marksman" in self.champs.get(b, {}).get("tags", []))
        cond = {
            "always": True,
            "no_tanks": ep["n"] >= 3 and ep["tanks"] <= 1,
            "many_tanks": ep["tanks"] >= 3,
            "all_melee": ep["n"] >= 3 and ep["melee"] >= min(4, ep["n"]),
            "squishy": ep["n"] >= 3 and tot.get("FR", 0) <= 3,
            "no_cc": ep["n"] >= 3 and tot.get("CC", 0) <= 3,
            "class_banned:Marksman": banned_marksmen >= 3,
        }
        for c in self.pack["cheese"]:
            if c["role"] != role or c["id"] in taken or not profile.owns(c["id"]) or marks.get(c["id"]) == "ban":
                continue
            if not cond.get(c["trigger"], False):
                continue
            r = self.score(c["id"], ctx)
            if c["trigger"] == "always" and r["score"] < 0.5:
                continue
            r["reasons"] = [c["why"]] + [x for x in r["reasons"] if x != c["why"]][:1]
            r["special"] = c["trigger"] != "always"
            out.append(r)
        # dynamic: off-meta champ their comp really hates
        for cid in self.champs:
            if cid in taken or not self.role_ok(cid, role, profile) or not profile.owns(cid):
                continue
            if self.tier(cid, role) in ("C", "D") and ep["n"] >= 3:
                e, why = self.vs_enemy(cid, ep)
                if e >= 0.75 and why:
                    r = self.score(cid, ctx)
                    if r["score"] < GRADES[3][0]:
                        continue
                    r["reasons"] = [f"Off-meta, but {why[0].lower() + why[1:]}"]
                    r["special"] = True
                    out.append(r)
        out.sort(key=lambda r: (r.get("special", False), r["score"]), reverse=True)
        seen, res = set(), []
        for r in out:
            if r["id"] not in seen:
                seen.add(r["id"])
                res.append(r)
        return res[:2]

    def ban_recs(self, role, draft, profile, mine, hovers):
        """What hurts the champions YOU play in this role. (Generic 'strong in your role' only if you have no pool.)"""
        banned = set(draft["bans"])
        picked = {a["champ"] for a in draft["allies"] if a["champ"]} | {e["champ"] for e in draft["enemies"] if e["champ"]}
        protect = set(hovers) | {a["hover"] for a in draft["allies"] if a["hover"]} | set(mine)
        worst = dict(profile.worst_matchups())
        out = []
        for cid, c in self.champs.items():
            if cid in banned or cid in picked or cid in protect:
                continue
            st = self.stat(cid, role)
            if not (st or role in c["positions"][:2]):
                continue
            s, why, hits = 0.0, None, 0
            for p in mine:
                real = self.pair(role, p, cid)
                if real and real[0] <= 0.475:
                    s += (0.5 - real[0]) * 8
                    hits += 1
                    if not why or real[0] < float(why[1]):
                        why = (f"Your {self.champs[p]['name']} only wins {round(real[0] * 100)}% vs it", real[0])
                elif not real and cid in self.champs[p].get("weak_vs", []):
                    s += 0.15
                    hits += 1
                    why = why or (f"Counters your {self.champs[p]['name']}", 0.5)
            if hits > 1 and why:
                why = (why[0] + f" (+{hits - 1} more of yours)", why[1])
            if cid in worst:
                s += 0.6
                why = (f"You lose to it ({round(worst[cid] * 100)}% wins)", 0)
            if marks.get(cid) == "hate":
                s += 0.7
                why = ("You hate playing against it", 0)
            if marks.get(cid) == "ban":
                s += 5.0
                why = ("On your ban list", 0)
            if not mine:  # no pool yet: fall back to what's strong in the lane
                tv = TIER_VALUE[self.tier(cid, role)]
                s += 0.5 * tv
                why = why or ("S tier in this lane", 0) if tv >= 1.0 else why
            if st and s > 0:
                s += min(0.1, st["pr"] * 1.0)  # popular = you'll actually face it
            if s >= 0.15 and why:
                out.append({"id": cid, "score": round(s, 2), "reasons": [why[0]]})
            elif marks.get(cid) in ("ban", "hate"):  # marked champions always get a slot, even outside your lane
                out.append({"id": cid, "score": round(s + 1, 2), "reasons": [why[0] if why else "You marked it"]})
        out.sort(key=lambda r: -r["score"])
        out = out[:RECS]
        if len(out) < RECS:  # always a full list: then what's strongest / most played in your lane
            skip = banned | picked | protect | {r["id"] for r in out}
            fill = []
            for cid, c in self.champs.items():
                if cid in skip:
                    continue
                st = self.stat(cid, role)
                in_lane = bool(st and st["rr"] >= 0.1) or role in c["positions"][:2]
                tier = self.tier(cid, role)
                score = TIER_VALUE[tier] * 0.5 + min(0.5, (st["pr"] if st else 0) * 4)
                if not in_lane:
                    score -= 10
                if tier in ("S", "A"):
                    why = f"{tier} tier in this lane" + (f" ({round(st['wr'] * 100)}% wins)" if st else "")
                elif st and st["pr"] >= 0.03:
                    why = f"Picked often here ({round(st['pr'] * 100)}% of games)"
                else:
                    why = "Next best ban for this lane"
                fill.append({"id": cid, "score": round(score, 2), "reasons": [why], "general": True})
            fill.sort(key=lambda r: -r["score"])
            out += fill[:RECS - len(out)]
        return out

    def build(self, cid, role):
        """Most played runes + build + skill order for this champion, with icons. Other lane if none in this one."""
        builds = self.pack.get("builds", {})
        b, used = builds.get(role, {}).get(cid), role
        if not b:
            others = [r for r in ROLES if builds.get(r, {}).get(cid)]
            if not others:
                return None
            used = max(others, key=lambda r: (self.stat(cid, r) or {}).get("rr", 0))
            b = builds[used][cid]
        v = self.pack["version"]
        icons = self.pack.get("rune_icons", {})
        item = lambda i: dict(i, img=f"{DDRAGON}/cdn/{v}/img/item/{i['id']}.png")
        r = b["runes"]
        spell_info = self.pack.get("spell_info", {})
        spells = [{"id": i, "name": spell_info[str(i)]["name"], "img": f"{DDRAGON}/cdn/{v}/img/spell/{spell_info[str(i)]['img']}"}
                  for i in b.get("spells", []) if str(i) in spell_info]
        return {
            "role": used,
            "spells": spells,
            "runes": dict(r, shown=[{"id": pid, "name": n, "img": f"{DDRAGON}/cdn/img/{icons[str(pid)]}" if str(pid) in icons else None}
                                    for pid, n in zip(r["perks"], r["names"])]),
            "start": [item(i) for i in b["start"]],
            "core": [item(i) for i in b["core"]],
            "boots": [item(i) for i in b["boots"]],
            "later": [item(i) for i in b["later"]],
            "skills": b["skills"],
            "prio": b["prio"],
        }

    def item_class(self, cid):
        """Which kind of item buyer this champion is, for the situational table."""
        c = self.champs[cid]
        tr, tags = c["traits"], c.get("tags", [])
        crit = self.pack.get("situational", {}).get("groups", {}).get("crit", [])
        if ("Marksman" in tags and c["range"] == "R") or (cid in crit and c["dmg"] != "AP"):
            return "marksman"
        if tr.get("SU", 0) >= 2:
            return "enchanter"
        if tr.get("FR", 0) >= 3:
            return "tank"
        if c["positions"][0] == "UTILITY" and ("Tank" in tags or tr.get("EN", 0) >= 3):
            return "tank"  # engage / hook supports don't build like mages
        if c["dmg"] == "AP":
            return "mage"
        return "assassin" if tr.get("BU", 0) >= 3 else "bruiser"

    def enemy_triggers(self, enemies):
        """What's notable about the enemy team, most important first: [(trigger, champions behind it)]."""
        groups = self.pack.get("situational", {}).get("groups", {})
        in_group = lambda g: [c for c in enemies if c in groups.get(g, [])]
        with_trait = lambda k, n: [c for c in enemies if self.t(c, k) >= n]
        mix = self.damage_mix(enemies)
        out = []
        if in_group("heal"):
            out.append(("heal", in_group("heal")))
        if len(enemies) >= 4 and mix["AP"] <= 1:
            out.append(("ad_heavy", []))
        if len(enemies) >= 4 and mix["AD"] <= 1:
            out.append(("ap_heavy", []))
        if len(with_trait("FR", 3)) >= 2:
            out.append(("tanks", with_trait("FR", 3)))
        if len(with_trait("BU", 3)) >= 2:
            out.append(("burst", with_trait("BU", 3)))
        if sum(self.t(c, "CC") for c in enemies) >= 9:
            out.append(("cc", []))
        if len(with_trait("DI", 3)) >= 2:
            out.append(("dive", with_trait("DI", 3)))
        if in_group("shield"):
            out.append(("shields", in_group("shield")))
        if in_group("crit"):
            out.append(("crit", in_group("crit")))
        if in_group("stealth"):
            out.append(("stealth", in_group("stealth")))
        return out

    def live_triggers(self, enemies):
        """What the enemy team is ACTUALLY doing right now, from their items and kills (Riot shows both in game).
        enemies: [{champ, items: [ids], kills, deaths}]. Returns ([(trigger, champs, why)], damage_mix_known)."""
        info = self.pack.get("item_info", {})
        name = lambda c: self.champs[c]["name"]
        per = {}
        for e in enemies:
            c = e.get("champ")
            if not c or c not in self.champs:
                continue
            its = [info[str(i)] for i in e.get("items") or [] if str(i) in info]
            has = lambda tag, g=900: sum(1 for it in its if tag in it["tags"] and it["gold"] >= g)
            per[c] = {"heal": any(it.get("heal") and it["gold"] >= 800 for it in its),
                      "armor": has("Armor"), "mr": has("SpellBlock"), "hp": has("Health"),
                      "ad": has("Damage", 1100), "ap": has("SpellDamage", 1100), "crit": has("CriticalStrike", 1000) > 0,
                      "kills": e.get("kills", 0), "deaths": e.get("deaths", 0)}
        out = []
        healers = [c for c, p in per.items() if p["heal"]]
        if healers:
            out.append(("heal", healers, ", ".join(name(c) for c in healers[:2]) + ": lifesteal / omnivamp item"))
        fed = [c for c, p in per.items() if p["kills"] >= 5 and p["kills"] - p["deaths"] >= 4]
        for c in fed:
            kind = self.champs[c]["dmg"]
            if kind in ("AD", "AP"):
                out.append(("ad_heavy" if kind == "AD" else "ap_heavy", [c],
                            f"{name(c)} is fed ({per[c]['kills']}/{per[c]['deaths']})"))
        armor = [c for c, p in per.items() if p["armor"] >= 2]
        if sum(p["armor"] for p in per.values()) >= 4 or any(p["armor"] >= 3 for p in per.values()):
            out.append(("armor_stack", armor or [c for c, p in per.items() if p["armor"]], "they're stacking armor"))
        mr = [c for c, p in per.items() if p["mr"] >= 2]
        if sum(p["mr"] for p in per.values()) >= 4 or any(p["mr"] >= 3 for p in per.values()):
            out.append(("mr_stack", mr or [c for c, p in per.items() if p["mr"]], "they're stacking magic resist"))
        tanky = [c for c, p in per.items() if p["hp"] >= 2 and (p["armor"] or p["mr"])]
        if len(tanky) >= 2:
            out.append(("tanks", tanky, "they're building health"))
        crit = [c for c, p in per.items() if p["crit"]]
        if crit:
            out.append(("crit", crit, "crit items"))
        ad, ap = sum(p["ad"] for p in per.values()), sum(p["ap"] for p in per.values())
        known = ad + ap >= 6
        if known and ap <= 0.25 * (ad + ap):
            out.append(("ad_heavy", [], f"their items are almost all AD ({ad} vs {ap})"))
        elif known and ad <= 0.25 * (ad + ap):
            out.append(("ap_heavy", [], f"their items are almost all AP ({ap} vs {ad})"))
        return out, known

    def lane_opponents(self, enemies, role):
        """The enemies you actually fight in lane: your direct opponent, plus the other bot laner when you're bot or support."""
        if not role:
            return []
        roles = {role} | ({"BOTTOM", "UTILITY"} if role in ("BOTTOM", "UTILITY") else set())
        return [e["champ"] for e in enemies if e.get("champ") and e.get("role") in roles]

    def lane_triggers(self, lane):
        """What the people you lane against will do to you in the first 15 minutes: [(trigger, champions, why)]."""
        lane = [c for c in (lane or []) if c in self.champs]
        if not lane:
            return []
        names = " + ".join(self.champs[c]["name"] for c in lane)
        kinds = [self.champs[c]["dmg"] for c in lane]
        out = []
        if all(k == "AP" for k in kinds):
            out.append(("lane_ap", lane, f"your lane ({names}) deals magic damage"))
        elif all(k == "AD" for k in kinds):
            out.append(("lane_ad", lane, f"your lane ({names}) deals physical damage"))
        if sum(self.t(c, "CC") for c in lane) >= 3:
            out.append(("lane_cc", lane, f"your lane ({names}) has a lot of crowd control"))
        if sum(self.t(c, "PO") for c in lane) >= 4:
            out.append(("lane_poke", lane, f"your lane ({names}) will poke you a lot"))
        return out

    def _trigger_names(self, enemies, live, lane):
        dynamic, known = self.live_triggers(live) if live else ([], False)
        names = {t for t, _, _ in self.lane_triggers(lane)} | {t for t, _, _ in dynamic}
        names |= {t for t, _ in self.enemy_triggers(enemies) if not (known and t in ("ad_heavy", "ap_heavy"))}
        return names

    SPELL_FOR = {"heal": (14, "they heal: Ignite cuts it", None),
                 "cc": (1, "lots of crowd control: Cleanse breaks it", ("marksman", "mage", "assassin", "bruiser")),
                 "lane_cc": (1, "your lane has lots of crowd control: Cleanse breaks it", ("marksman", "mage", "assassin", "bruiser")),
                 "burst": (3, "burst champions: Exhaust shuts one down", ("marksman", "mage")),
                 "dive": (3, "they dive: Exhaust shuts one down", ("marksman", "mage"))}

    def spell_swaps(self, cid, enemies, build=None, live=None, lane=None):
        """Summoner spells worth swapping in for THIS game (your usual pair comes from the build)."""
        info = self.pack.get("spell_info", {})
        if not info or cid not in self.champs:
            return []
        have = {s["id"] for s in (build or {}).get("spells", [])}
        who, names, out, v = self.item_class(cid), self._trigger_names(enemies, live, lane), [], self.pack["version"]
        for trig in ("heal", "cc", "lane_cc", "burst", "dive"):
            if trig not in names:
                continue
            sid, why, classes = self.SPELL_FOR[trig]
            if sid in have or any(x["id"] == sid for x in out) or str(sid) not in info or (classes and who not in classes):
                continue
            out.append({"id": sid, "name": info[str(sid)]["name"], "why": why,
                        "img": f"{DDRAGON}/cdn/{v}/img/spell/{info[str(sid)]['img']}"})
        return out[:2]

    def situational(self, cid, enemies, build=None, live=None, owned=(), lane=None):
        """Items for THIS game, on top of the normal build. Max 4 + a control ward, one pair of boots.
        live = enemy items/kills right now (see live_triggers): checked first, and it overrides the champion-based guess."""
        table = self.pack.get("situational", {}).get("rows", [])
        if not table or cid not in self.champs:
            return []
        who = self.item_class(cid)
        v = self.pack["version"]
        core_ids = {str(i["id"]) for k in ("core", "boots") for i in (build or {}).get(k, [])}
        owned_ids = {str(i) for i in owned}
        dynamic, known = self.live_triggers(live) if live else ([], False)
        triggers, why_live = [], {}
        for trig, champs, why in self.lane_triggers(lane):    # the people you lane against come FIRST
            why_live.setdefault(trig, why)
            triggers.append((trig, champs))
        for trig, champs, why in dynamic:
            why_live.setdefault(trig, why)
            triggers.append((trig, champs))
        for trig, champs in self.enemy_triggers(enemies):
            if known and trig in ("ad_heavy", "ap_heavy"):
                continue                      # real items beat the champion-based guess
            if trig in why_live:              # already seen live: merge the champions
                triggers = [(t, list(dict.fromkeys(c + champs)) if t == trig else c) for t, c in triggers]
            else:
                triggers.append((trig, champs))
        out, seen, boots = [], set(), False
        for trigger, champs in triggers:
            for row in table:
                if row["trigger"] != trigger or not ({"all", who} & set(row["who"])):
                    continue
                if row["id"] in seen or row["id"] in owned_ids:
                    continue
                is_boots = row["why"].startswith("boots:")
                if is_boots and boots:
                    continue
                if len([x for x in out if x["id"] != "2055"]) >= 4 and row["id"] != "2055":
                    continue
                seen.add(row["id"])
                boots = boots or is_boots
                out.append({"id": row["id"], "name": row["name"], "why": row["why"], "trigger": trigger,
                            "live": why_live.get(trigger), "champs": champs[:3], "early": row["id"] in core_ids,
                            "img": f"{DDRAGON}/cdn/{v}/img/item/{row['id']}.png"})
        return out

    def my_pick(self, cid, opp, ctx):
        c = self.champs.get(cid)
        if not c:
            return None
        lane, lane_why = self.lane_total(cid, ctx)
        opp2 = ctx.get("opp2")
        return {"id": cid, "styles": c["styles"], "play": c.get("play", ""),
                "vs": self.champs.get(opp, {}).get("vs", "") if opp else "",
                "opp2": opp2, "vs2": self.champs.get(opp2, {}).get("vs", "") if opp2 else "",
                "lane": round(lane, 2), "lane_why": lane_why, "build": self.build(cid, ctx["role"])}


def role_label(role):
    return {"TOP": "Top", "JUNGLE": "Jungle", "MIDDLE": "Mid", "BOTTOM": "Bot", "UTILITY": "Support"}.get(role, role or "?")


__all__ = ["Engine", "ROLES", "grade", "role_label"]
