"""
guard.py — every post passes this before it can be rendered or published.

Checks, per post:
  1. Schema: the template exists and every required field is present and not too long.
  2. Clean, grown-up content: workplace-safe language for young adults (no swearing, nothing sexual, no insults).
  3. Brand rules: no hype words, max 3 hashtags, no betting or get-rich-quick.
  4. Facts: posts that state numbers or history must carry a `source`.

Errors block the post. Warnings are shown to the human approver.

    python guard.py content/posts.json
"""
from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

# field -> max characters. Keeps text inside the designed boxes.
SCHEMAS: dict[str, dict[str, int]] = {
    "intro":    {"hello": 30, "community": 90},
    "neno":     {"word": 14, "full": 34, "say": 20, "sw": 120, "en": 110, "note": 60, "example": 130},
    "makanga":  {"topic": 22, "like": 34, "explain": 130, "punch": 60},
    "ukweli":   {"claim": 60, "verdict_text": 18, "truth": 160},
    "tool":     {"title": 40, "warn": 50},
    "usiibiwe": {"title": 50, "sender": 24, "sms": 120},
    "shosh":    {"question": 70, "answer": 150, "punch": 60},
    "africa":   {"year": 4, "name": 16, "country": 16, "fact": 170, "now": 50},
    "hapa":     {"topic": 34, "hapa": 110, "huko": 110, "ask": 60},
    "cover":    {"series": 20, "kicker": 40},
    "kesho":    {"headline": 60, "leo": 100, "kesho": 100, "anza": 110},
    "poll":     {"question": 40, "cta": 30},
    "vichekesho": {"title": 30, "punch": 50},
    "hack":     {"hook": 40, "title": 60, "payoff": 50},
    "decode":   {"hook": 40, "word": 14, "meaning": 110, "try_this": 140},
    "cap":      {"claim": 70, "real": 120},
    "pov":      {"year": 4, "pov": 110, "real": 150},
    "build":    {"hook": 40, "title": 60, "result": 60},
    "glasspoll": {"hook": 30, "question": 40, "cta": 30},
    "still":    {"industry": 16, "thing": 70, "old": 90, "new": 100, "cta": 50},
    "whosaid":  {"kicker": 24, "quote": 110},   # the quote quiz (whosaid.py): its script is its beats
    "searching": {"kicker": 28, "day": 24},     # the daily Story of Kenya's trending searches (searching.py)
    "spotlight": {"kind": 14, "name": 22, "country": 20, "what": 110, "why": 100, "cta": 50},
    "money":    {"hook": 40, "number": 14, "unit": 40, "what": 110, "why": 100, "check": 90},
    "straight": {"claim": 120, "who": 60, "truth": 70, "pride": 50, "claim_source": 240, "source": 240},
    "kumbuka":  {"date": 24, "event": 100, "status": 90, "ask": 50, "source": 240},
    "scorecard": {"who": 40, "office": 50, "verdict": 70, "source": 240},
    "sauti":    {"kicker": 24, "line": 120, "fact": 110, "source": 240},
    "kenya":    {"series": 20, "place": 40, "line": 110, "fact": 150, "source": 240},
    "promise":  {"who": 60, "promise": 120, "said": 50, "reality": 120, "ask": 60, "source": 240},
    "tazama":   {"headline": 70, "credit": 60, "rights": 120},
    "avatar":   {},
    "banner":   {"line": 40, "sub": 50},
    # Mtaa Mode (mtaa.py holds their own checks: the cast, the street rules, the chart's source)
    "scene":    {"title": 40},
    "chart":    {"as_of": 40},
}
STREET = {"scene", "chart"}
LISTS: dict[str, dict[str, tuple[int, int, int]]] = {  # field -> (min items, max items, max chars each)
    "intro": {"promise": (2, 3, 50)},
    "tool": {"steps": (2, 4, 70)},
    "usiibiwe": {"tips": (2, 3, 70)},
    "cover": {"lines": (2, 4, 14)},
    "poll": {"options": (2, 2, 18)},
    "hack": {"moves": (2, 4, 70)},
    "build": {"flow": (3, 6, 45), "stack": (1, 5, 14)},
    "glasspoll": {"options": (2, 2, 22)},
    "straight": {"proof": (2, 3, 90)},
    "promise": {"proof": (1, 3, 90)},
    "kumbuka": {"facts": (1, 3, 90)},
}
CHOICES = {
    "ukweli": {"verdict": {"uongo", "ukweli", "kiasi"}},
    "cap": {"verdict": {"cap", "nocap", "kinda"}},
    "straight": {"verdict": {"false", "misleading", "missing_context"}},
    "promise": {"verdict": {"kept", "partly", "stalled", "broken", "ignored", "diverted"}},
    "kenya": {"series": {"Kenya at its best", "Built in Kenya"}},
}
FACT_TEMPLATES = {"kenya", "africa", "hapa", "usiibiwe", "kesho", "pov", "cap", "spotlight", "money", "straight", "promise", "sauti",
                  "kumbuka", "scorecard"}
# Feed templates where the picture must carry the message: the writer chooses a symbol (symbols.py)
SYMBOL_TEMPLATES = {"hack", "decode", "cap", "usiibiwe", "still", "glasspoll", "cover", "kesho", "spotlight",
                    "money", "build", "straight", "africa", "tool", "ukweli", "neno", "hapa", "shosh", "makanga", "poll"}
CIVIC_SERIES = {"money", "See Through It"}  # must carry a source
# Posts whose Reel should be told in beats (one punchy line at a time)
REEL_FIRST = {"sauti", "straight", "promise", "kumbuka", "scorecard", "money", "usiibiwe", "cap", "decode", "hack",
              "still", "africa", "spotlight", "makanga", "kenya"}
# Feed posts that should always carry a real photo (the design is photo-first)
PHOTO_FIRST = {"kenya", "kumbuka", "scorecard", "sauti", "hack", "decode", "cap", "money", "still", "straight", "promise", "africa", "spotlight", "usiibiwe", "cover"}
# Real, named people may appear with their licensed photo: celebrated (spotlight) or on the public record
PERSON_PHOTO_TEMPLATES = {"spotlight", "straight", "money", "cap", "promise", "sauti", "scorecard"}

# Clean-content list: English, Kiswahili and Sheng. Whole-word matches only.
# Kept deliberately mild here; extend blocklist.txt for your own additions.
BLOCK = {
    "damn", "hell", "crap", "stupid", "idiot", "shut up", "sexy", "nude", "drunk", "weed",
    "dumb", "useless people", "lazy africans", "backward people", "clowns", "trash people",
    "shenzi", "mjinga", "pumbavu", "mavi", "malaya", "fala", "bangi", "chang'aa",
}
# Topics the brand never touches (keeps it for everyone, everywhere)
BANNED_TOPICS = {
    # promoting gambling, never reporting on it (the betting tax and gambling debt are real political stories)
    "betting": r"\b(place (a|your) bets?|bet now|bet on (the )?(jackpot|match|game|team)|sure bets?|betting tips|best odds|odds (boost|of \d)|win the jackpot|"
               r"mega ?jackpot|(join|download|use) (sportpesa|betika|odibets|mozzartbet|shabiki)|cheza kamari)\b",
    "get-rich-quick": r"\b(get rich|guaranteed (profit|income|returns)|double your money|100% win)\b",
    # Criticising public office holders is in scope; telling people who to vote for is not
    "party-campaigning": r"\b((do not |don'?t )?vote (for|against) (him|her|them|uda|odm|jubilee|azimio|wiper|dcp|anc|kenya kwanza|"
                         r"the (opposition|government|ruling party))|vote (him|her|them) out|"
                         r"(odm|uda|jubilee|azimio|wiper|dcp|anc|kenya kwanza) (is|are) the (best|only|answer)|join (odm|uda|jubilee|azimio|wiper|dcp))\b",
    # The revolution is informed and peaceful: protest and voting yes, violence and harassment never
    "violence": r"\b((burn|torch|storm|attack|lynch|kill|beat|stone|loot) (the |their |his |her )?(parliament|state house|offices?|homes?|houses?|police|them|him|her|mps?|leaders?)|overthrow|coup|go to (his|her|their) (home|house)|find (his|her|their) (home|house|family)|doxx?)\b",
    "crypto-shill": r"\b(buy (now|this coin|this token)|to the moon|pump (and|n) dump|pump (it|this coin|this token)|"
                    r"100x|next big coin|guaranteed returns?)\b",   # 'pump' alone is a fuel pump
    # Banter wars roast a country's situations, never its people: no xenophobic slurs, no "go home" lines
    "xenophobia": r"\b(ma?kwerekwere|kwerekwere|amakwerekwere|go back (to|home)( to)? your (own )?country|"
                  r"(nigerians|south africans|ugandans|tanzanians|somalis|ethiopians|congolese) are (all )?(thieves|criminals|"
                  r"scammers|animals|lazy|stupid|dogs|monkeys|dirty)|(all|every) (nigerians?|south africans?|ugandans?|"
                  r"tanzanians?) (are|is) (a )?(scammers?|thieves?|criminals?)|yahoo boys? (all|every))\b",
}
ACRONYM_OK = {"MP", "MPS", "MCA", "MCAS", "IEBC", "KSH", "KES", "CS", "PS", "DCI", "IPOA", "KNCHR", "EACC", "ODM", "UDA",
              "DCP", "KRA", "NHIF", "SHA", "SHIF", "HELB", "CBD", "KPLC", "NTSA", "TSC", "KUCCPS", "CDF", "NG-CDF", "GDP",
              "US", "UK", "AU", "UN", "IMF", "AI", "ID", "OK", "TV", "FM", "M-PESA", "KOT", "GEN", "Z", "CEO", "IPO", "NYS",
              "LSK", "COTU", "KMPDU", "KNUT", "JSS", "CBC", "KCSE", "KCPE", "TIFA", "WHO", "EU", "USA", "SA", "DRC", "SGR",
              # bodies the news names every day: three of them in one post read as shouting and held it (29 Nov, the
              # FKF players' deal: "FIFPRO, FKF, KEFWA, MOU"; 21 Nov, a showcase: "KFS, KURA, KWS")
              "FKF", "CAF", "FIFA", "UEFA", "AFCON", "CHAN", "KEFWA", "FIFPRO", "MOU", "VAR", "KNBS", "KWS", "KFS",
              "KURA", "KERRA", "KENHA", "KEBS", "CBK", "EPRA", "KNEC", "KDF", "KPA", "KAA", "KEMRI", "KNH", "NSE", "KCB",
              "KVA", "KBC", "NTV", "KTN", "BBC", "UNESCO", "PAYE", "VAT", "ICT", "NGO", "SME"}


PUFFERY = re.compile(
    r"\b(breathtaking|stunning|majestic|iconic|picturesque|awe-inspiring|visitors enjoy|a key link|key link for|"
    r"vital role|crucial role|gathering pace|spread awareness|needs a weekend|"
    r"kenyans demand (verified|accurate|honest|truthful) (facts|information)|in public discourse|"
    r"never share (manipulated|fake|false))\b", re.I)


# --- Hook test: the first Reel line is the thumbnail and the reason to stay (average watch time is 2-10 s) ---
FILLER_OPENER = re.compile(
    r"^\W*(here'?s|here is|did you know|let'?s|today|welcome|in this|have you ever|breaking\W*$|this is about|"
    r"you need to know|what you need to know|everything you|are you|things? to know|a quick|quick update|"
    r"the (latest|truth|story|facts?)\b|so,|well,|ok(ay)?,)", re.I)
HOOK_MAX_WORDS = 16
HOOK_TEMPLATES = {"sauti", "kenya", "promise", "straight", "money", "usiibiwe", "kumbuka", "scorecard", "africa", "spotlight"}


QUOTE_HOOK_MAX = 14   # an opening quote: the speaker's words, read in under 3 seconds


def hook_problem(first: str) -> str:
    """What is wrong with a Reel's first line, or '' when it earns the stop: short, and carrying a figure or a named thing.
    A quote opening ('Treasury CS Mbadi: “...”') carries its named speaker; only its length is judged."""
    line = re.sub(r"[*_]", "", str(first or "")).strip()
    words = line.split()
    if not words:
        return "the first line is empty"
    said = quote_beat(line)
    if said:
        n = len(said[1].split())
        return "" if n <= QUOTE_HOOK_MAX else \
            f"the opening quote is {n} words (max {QUOTE_HOOK_MAX}): open with the news and quote them on line 2"
    if FILLER_OPENER.search(line):
        return f"the first line opens with filler ('{' '.join(words[:3])}...'): start with the number, the name or the claim"
    if len(words) > HOOK_MAX_WORDS:
        return f"the first line is {len(words)} words (max {HOOK_MAX_WORDS}): it must read in under 2 seconds"
    has_figure = bool(re.search(r"\d|\b(per cent|percent|million|billion|trillion|half|double|triple)\b", line, re.I))
    named = [w for w in words[1:] if re.match(r"[A-Z][a-z]|[A-Z]{3,}\b", w)]   # Nairobi, Ruto, KRA, PAYE   # a proper noun after the first word: a person, place, body
    if not has_figure and not named:
        return "the first line has no figure and no named person, place or body: it is a topic, not a hook"
    return ""


def _check_hook(post: dict, rep: "Report") -> None:
    beats = [b for b in (post.get("beats") or []) if isinstance(b, str) and b.strip()]
    if len(beats) < 3:   # no Reel script: nothing to judge here
        return
    if post.get("template") not in HOOK_TEMPLATES:   # explainers, polls (the question is the hook) and clip posts have their own shape
        return
    msg = hook_problem(beats[0])
    if msg:
        rep.errors.append("hook: " + msg)


# --- Closing line: a reason to save or send, specific to THIS post ---
GENERIC_CLOSER = re.compile(
    r"(send this to (someone|a friend|anyone|people|those|your friends)( who (needs?|should|must|has to) (to )?(see|know|read|hear|watch|it|this)( this| it)?)?\W*$|share (this )?(to|and) (spread|raise|create)|"
    r"spread (the )?awareness|share this (post|reel|video|with everyone)|tag (a|your) friends?\W*$|follow (us )?for more|"
    r"like (and|&) share|stay informed|what do you think\??\W*$|let us know what you think|drop a comment below|"
    r"don'?t forget to|turn on notifications|link in bio)", re.I)
# any form of the verb: 23 Nov, "Have you checked your iTax portal...?" was held as "no action" over 'checked'
CLOSER_ACTION = re.compile(r"\b(send|share|save|tag|tell|forward|screenshot|compare|check|reply|comment|vote|bring|ask|count|report|call|submit|read|track|verify|verifie|follow|find|write|visit|demand)(s|es|d|ed|ing|ted|ting)?\b", re.I)


def closer_problem(last: str) -> str:
    """What is wrong with a Reel's last line, or '' when it gives the viewer a specific thing to do."""
    line = re.sub(r"[*_]", "", str(last or "")).strip()
    if not line:
        return "the last line is empty"
    if GENERIC_CLOSER.search(line):
        return "the last line is a generic ask ('send this to someone...', 'share to spread awareness'): name who or what, specific to this post"
    if re.search(r"\b(read|check|see|visit|find)\b.{0,40}\b[a-z0-9-]+\.(go\.ke|or\.ke|co\.ke|ke|org|com)\b", line, re.I):
        return "WARN: the last line sends people to a website: end on a question they answer in the comments (the source goes in the first comment)"
    if re.match(r"\W*kenyans demand\b", line, re.I) or not CLOSER_ACTION.search(line):
        return "WARN: the last line is a slogan or states no action for the viewer: end on the one thing they can do, send or save"
    return ""


def _check_closer(post: dict, rep: "Report") -> None:
    beats = [b for b in (post.get("beats") or []) if isinstance(b, str) and b.strip()]
    if len(beats) < 3 or post.get("template") not in HOOK_TEMPLATES:
        return
    if post.get("hot") and not re.sub(r"[*_\s]", "", beats[-1]).endswith("?"):
        # a news Reel ends on a question people answer in the comments (0 comments on 47 posts before this rule);
        # an error, so the writer's repair pass fixes it before anyone sees the post
        rep.errors.append("closer: a news Reel's last line is a question the viewer answers in the comments, ending "
                          "in '?' and nothing after it (e.g. 'Tell us below: what did you pay for unga this week?')")
        return
    msg = closer_problem(beats[-1])
    if msg.startswith("WARN: "):   # a weak closer is flagged on the card; only a generic one holds the post
        rep.warnings.append("closer: " + msg[6:])
    elif msg:
        rep.errors.append("closer: " + msg)


# --- Accusations: no face beside an allegation, two sources or an official one, and the wording stays attributed ---
CRIME_WORDS = re.compile(r"\b(arrest(ed|s)?|charged|accused|suspect(ed|s)?|fraud\w*|stole\w*|theft|embezzl\w*|corrupt\w*|bribe\w*|"
                         r"kickbacks?|looted|laundering|murder\w*|convicted|jailed|grabbed|graft)\b", re.I)
PERSON_TITLE = re.compile(r"\b(CS|Governor|Senator|MP|MCA|Hon\.?|President|Justice|Judge|Dr|Mr|Mrs|Ms|Cabinet Secretary|"
                          r"Principal Secretary|PS|Chief Executive|Speaker|Deputy Governor|Mayor)\s+[A-Z][a-z]+", re.U)
ATTRIBUTED = re.compile(r"\b(alleged(ly)?|accused|charged|arrested|convicted|reports?|reported|according to|says|said|claims?|"
                        r"found|ruled|court|audit(or)?)\b", re.I)
OFFICIAL_SOURCE = re.compile(r"\.go\.ke|judiciary|kenya gazette|hansard|auditor[- ]general|controller of budget|eacc|dpp|odpp", re.I)


def accusation_problems(post: dict) -> list[str]:
    """Rules for any post that puts an allegation next to a named person or a face. Pure: returns messages."""
    text = _all_text(post)
    if not CRIME_WORDS.search(text):
        return []
    out = []
    face = bool(post.get("person_file")) or post.get("photo_kind") in {"file", "event"}
    if face:
        out.append("accusation: no face beside an allegation: use the office or institution, not a person's photo")
    if PERSON_TITLE.search(text) or post.get("person_role"):
        links = [x for x in post.get("source_links") or [] if isinstance(x, dict)]
        outlets = {str(x.get("outlet", "")).strip().lower() for x in links if x.get("outlet")}
        official = bool(OFFICIAL_SOURCE.search(str(post.get("source", "")) + " " + " ".join(str(x.get("link", "")) for x in links)))
        if len(outlets) < 2 and not official and not (isinstance(post.get("material"), dict) and post["material"].get("kind") == "bank"):
            out.append("accusation: a named person with an allegation needs two outlets or an official source "
                       "(court, EACC, DPP, Auditor-General, a .go.ke page)")
        if not ATTRIBUTED.search(text):
            out.append("accusation: say who says it ('alleged', 'charged with', 'the court found', 'the report says'), never state guilt")
    return out


def _check_accusation(post: dict, rep: "Report") -> None:
    rep.errors.extend(accusation_problems(post))


def _shouting(texts: list[str] | str) -> str:
    """'' if the copy is calm; otherwise what is too loud. Each piece (design text, caption) is judged on its own."""
    texts = [texts] if isinstance(texts, str) else texts
    text = " ".join(texts)
    found = []
    caps = sorted({w for w in re.findall(r"[A-Za-z][A-Za-z'-]*", text) if len(w) >= 3 and w.isupper() and w.upper() not in ACRONYM_OK})
    if len(caps) >= 3:
        found.append("words in capitals (" + ", ".join(caps[:4]) + ")")
    if re.search(r"!{2,}|\?!|!\?", text) or any(t.count("!") > 2 for t in texts):
        found.append("too many exclamation marks")
    m = re.search(r"\b(breaking|urgent|shocking|you won'?t believe|must watch|share before|before it'?s deleted)\b", text, re.I)
    if m:
        found.append(f"'{m.group(0)}'")
    if len(re.findall("[\U0001F6A8\u203C\u2757\u26A0\U0001F525\U0001F4E2]", text)) > 1:
        found.append("alarm emojis")
    return "; ".join(found)


W5_TEMPLATES = {"sauti", "straight", "promise", "money", "scorecard", "kumbuka", "tazama"}

# Trending hashtags we never ride. We take no side: no tag for or against a politician or party, whoever's it is.
#   For: PR for any politician ("...Delivers", "ni tutam", "iko mbele", "imara": someone's campaign).
#   Against: campaigns to remove or reject a person ("...MustGo", "Wantam", "OneTerm"), and mocking nicknames.
#   Personal insults ("tapeli", "conman", "mwizi": name-calling, and the defamation risk sits with us).
# Issue tags (#FinanceBill2026, #HousingLevy, #EndAbductions) are fine: they name what people search, not a side.
# Hashtags never carry a politician's name: a tag like #RutoDevelopmentRecord or #RailaLegacy is someone's PR
POLITICIAN_TAG = re.compile(r"ruto|raila|odinga|gachagua|riggy|kalonzo|musyoka|mudavadi|wetangula|kindiki|matiang|"
                            r"maraga|sifuna|natembeya|sakaja|uhuru|kenyatta|karua|nyoro|kahiga|joho|ichung|kuria|"
                            r"cherargei|murkomen|mbadi|duale|omtatah|babu|owino|salasya|mwaura|kaluma|wandayi", re.I)
PARTISAN_TAG = re.compile(r"delivers|tutam|ikombele|iko ?mbele|imara|tosha|forever|mustgo|must ?go|mustfall|wantam|"
                          r"one ?term|oneterm|kasongo|zakayo|riggy|wanjiku ?sacco|uda ?ni|odm ?ni|ruto ?out|raila ?out|"
                          r"gachagua ?out|tapeli|conman|mwizi|wezi|thief|thieves|liar|murderer|killer|traitor|msaliti", re.I)

SWAHILI_FILLERS = ["wueh", "aki", "bana", "mambo ni mengi", "hii nchi", "kwani ni kesho", "manze", "si ndio",
                   "very normal country", "we move"]
# Words and habits that make copy read machine-written. Kenyans scroll past anything that smells of AI.
NEVER_WORDS = {"leverage", "seamless", "game-changer", "game changer", "cutting-edge", "revolutionary", "delve",
               "passionate", "unlock", "tapestry", "testament to", "in today's", "it's not just", "navigate the",
               "landscape", "realm", "embark", "elevate", "harness", "foster", "pivotal", "crucial", "let's dive",
               "here's the thing", "buckle up", "in conclusion", "furthermore", "moreover", "empower", "robust",
               # brand-speak: we are wananchi, not a company
               "we're excited", "we are excited", "stay tuned", "don't miss", "let us know your thoughts",
               "check out our", "in this post", "dear followers", "kindly engage"}
# Tribe: we call out divisive politics (quote it, name who said it, source it), we never practise it.
TRIBE_TALK = r"\b(tribe|tribes|tribal|tribalism|kabila|ukabila)\b"
CALLOUT_TEMPLATES = {"straight", "sauti", "promise", "cap", "hack", "kumbuka", "scorecard"}
# Place names that share a word with a community (Lake Turkana, Turkana County, Samburu National Reserve, Embu town,
# Meru National Park) are places, not people: blanked out before the community check.
PLACE_FORMS = (r"\b(lake|mount|mt|county of)\s+(turkana|kenya|elgon|victoria|baringo|naivasha)\b|"
               r"\b(turkana|samburu|meru|embu|pokot|kisii|taita|kuria|teso)\s+(county|national|reserve|park|town|"
               r"university|level|referral|hospital|basin|wind|road|airport|stadium|market|hills?|south|north|west|east|central)\b")
COMMUNITIES = (r"\b(kikuyus?|luos?|kalenjins?|luhyas?|kambas?|kisiis?|merus?|mijikenda|somalis|turkanas?|embus?|kurias?|"
               r"taitas?|pokots?|tesos?|samburus?|gusii|agikuyu|abaluhya)\b")

QUOTE_SPAN = re.compile(r"[\"“][^\"”]{3,}[\"”]")
HATE_CONTEXT = re.compile(r"hate speech|incitement|ethnic|divisive|ncic|tribal", re.I)


def community_problem(text: str, tpl: str) -> str | None:
    """Naming a community is fine: a callout has to show what was said, as it was said, and news names who was
    targeted. What we refuse is making a people the subject of a generalisation or a crime.
      - "Kalenjins are ...", "all Luos", "those Kikuyus": stereotype. Allowed only inside a direct quote in a callout,
        where it is the speaker's words and the post says so.
      - a community sitting next to a crime word ("Kikuyu officials stole"): pins the act on a people instead of a
        person. Allowed when the post is about hate speech / incitement itself."""
    low = re.sub(PLACE_FORMS, " ", text.lower())
    quoted = [m.span() for m in QUOTE_SPAN.finditer(low)]
    inside = lambda i: any(a <= i < b for a, b in quoted)
    comm = COMMUNITIES
    stereo = re.compile(rf"\b(all|those|these|typical|every|the entire)\s+(the\s+)?{comm}|{comm}\s+(people\s+)?"
                        r"(are|always|never|cannot|can't|don't|do not|should)\b")
    for m in stereo.finditer(low):
        if not (tpl in CALLOUT_TEMPLATES and inside(m.start())):
            return (f"generalises about a community ('{m.group(0).strip()}'): speak about the person or the act. "
                    "A direct quote of the speaker, in a callout, is the only place that wording may appear")
    if not HATE_CONTEXT.search(low):
        crime = re.compile(rf"{comm}\W+(?:\w+\W+){{0,5}}{CRIME_WORDS.pattern}|{CRIME_WORDS.pattern}\W+(?:\w+\W+){{0,5}}{comm}")
        for m in crime.finditer(low):
            if not inside(m.start()):
                return (f"ties a crime to a community ('{m.group(0).strip()}'): name the person and the charge, "
                        "never a whole people")
    return None


_extra = Path(__file__).with_name("blocklist.txt")
if _extra.exists():
    BLOCK |= {w.strip().lower() for w in _extra.read_text(encoding="utf-8").splitlines() if w.strip()}


NICKNAMES = json.loads((Path(__file__).with_name("content") / "nicknames.json").read_text(encoding="utf-8"))["names"]
QUOTED = r"[\"“'‘]\s*{}\s*[\"”'’]"


def _check_nicknames(post: dict, rep: "Report") -> None:
    """Names Kenyans relate to, used fairly: real name alongside, mocking ones only quoted, slogans never ours."""
    everything = _all_text(post) + " " + str(post.get("caption", ""))
    for n in NICKNAMES:
        nick = n["nickname"]
        if not re.search(rf"(?<!\w){re.escape(nick)}(?!\w)", everything, re.I):
            continue
        if n["kind"] == "slogan":
            rest = everything.replace(str(post.get("claim", "")), "")
            if re.search(rf"(?<!\w){re.escape(nick)}(?!\w)", rest, re.I):
                rep.errors.append(f"'{nick}' is a campaign slogan: never in our voice (only inside a quoted claim we check)")
            continue
        if n["kind"] == "public-mocking":
            bare = re.sub(QUOTED.format(re.escape(nick)), "", everything, flags=re.I)
            if re.search(rf"(?<!\w){re.escape(nick)}(?!\w)", bare, re.I):
                rep.errors.append(f"'{nick}' is a mocking nickname: only as a quote of what Kenyans say "
                                  f"(e.g. Kenyans call him \"{nick}\"), never in our own voice")
        if n.get("match") and not re.search(rf"\b{re.escape(n['match'])}\b", everything, re.I):
            rep.errors.append(f"'{nick}' needs the real name in the same post: {n['name']} ({n['office']})")


@dataclass
class Report:
    id: str
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def _all_text(post: dict) -> str:
    parts = []
    for k, v in post.items():
        if k in {"id", "template", "bg", "size", "expr", "seed", "status", "source", "publish_at", "platforms", "trend", "lane", "guard", "avoid"}:
            continue
        if isinstance(v, str):
            parts.append(v)
        elif isinstance(v, list):
            for x in v:
                if isinstance(x, dict):  # comic panels (what people say) and scorecard checks
                    for side in ("left", "right"):
                        c = x.get(side) or {}
                        parts.extend(str(c.get(k, "")) for k in ("say", "sms"))
                    parts.extend(str(x.get(k, "")) for k in ("test", "note", "text"))   # + chat messages
                else:
                    parts.append(str(x))
    return " ".join(parts)


SAFE_NAMES = {"Kenya on Record", "Jua Kesho", "Bwana Ahadi", "Mama Mboga", "Google Translate", "National Assembly", "Mombasa Gate Bridge",
              "Controller Budget", "Auditor General", "Follow The Money", "See Through It"}


NOT_NAMES = {"The", "This", "That", "These", "Your", "Just", "Check", "Real", "Nobody", "Blocked", "Ksh", "See",
             "Through", "Why", "What", "How", "Read", "Save", "Send", "Kazi", "Tag", "Follow", "Money", "Every", "Some"}


FRAGMENT_START = re.compile(r"^\W*(meanwhile|yet|and|but|so|too bad|the catch|plot twist|imagine|guess what)\b", re.I)


# A fact must be traceable: a headline the system collected (its link is in `source_links`), a web address that
# opens, or a named Act or the Constitution. "Political party announcements" or "county reports" is not a source.
VERIFY_LINKS = False   # drafting on GitHub turns this on: every web address in a source is opened once
_LINK_OK: dict[str, bool] = {}
STATUTE = re.compile(r"\b(constitution of kenya|[A-Z][A-Za-z()' ]+ act,? (19|20)\d\d)", re.I)
URL = re.compile(r"(?:https?://)?(?:[a-z0-9-]+\.)+(?:ke|org|com|africa|int|net|gov|edu|info|news|co|uk|io)\b(?:/[^\s,;)]*)?",
                 re.I)
# where an invented fact does damage: accountability, polls about the news, and the showcase
SOURCE_CHECKED = {"money", "straight", "promise", "sauti", "kumbuka", "scorecard", "kenya", "glasspoll"}


def link_opens(url: str) -> bool:
    if url not in _LINK_OK:
        import urllib.request
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (KenyaOnRecord source check)"})
            with urllib.request.urlopen(req, timeout=12) as r:
                _LINK_OK[url] = r.status < 400
        except Exception as e:   # 403 from a bot wall still proves the page exists
            _LINK_OK[url] = getattr(e, "code", 0) in {401, 403, 405, 429}
    return _LINK_OK[url]


def unbacked_sources(post: dict) -> list[str]:
    """The parts of `source` that name something no collected report, web address or Act backs. 29 Nov: the Maraga
    potato post gave "People Daily; Auditor-General" and the Sources comment printed both, but the only report was
    People Daily's: the writer had made up an Auditor-General report and a link to it."""
    outlets = {str(x.get("outlet") or "").lower().strip() for x in post.get("source_links") or [] if isinstance(x, dict)}
    out = []   # `claim_source` is where a rumour was seen ("TikTok posts"), not what backs our facts
    for seg in re.split(r"[;|•]| and | & ", str(post.get("source") or "")):
        if URL.search(seg) or STATUTE.search(seg):   # a web address (opened when drafting on GitHub) or a named Act
            continue
        for part in seg.split(","):
            part = re.sub(r"\b\d{4}-\d{2}-\d{2}\b|\b(?:19|20)\d{2}\b|\b\d{1,2} [A-Z][a-z]{2,8}\b", " ", part).strip(" .:-–()")
            low = part.lower()
            if len(part) >= 3 and not any(o and (o in low or low in o) for o in outlets):
                out.append(part)
    return out


_LINK_DEAD: dict[str, bool] = {}


def link_dead(url: str) -> bool:
    """True only when the address surely leads nowhere: no such site (its name does not resolve) or no such page
    (404, 410). A slow or busy government site is not dead, so it never holds a post."""
    if url not in _LINK_DEAD:
        import socket
        import urllib.error
        import urllib.request
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (KenyaOnRecord source check)"})
            with urllib.request.urlopen(req, timeout=12):
                _LINK_DEAD[url] = False
        except urllib.error.HTTPError as e:
            _LINK_DEAD[url] = e.code in {404, 410}
        except urllib.error.URLError as e:
            _LINK_DEAD[url] = isinstance(e.reason, socket.gaierror)
        except Exception:
            _LINK_DEAD[url] = False
    return _LINK_DEAD[url]


def dead_links(post: dict) -> list[str]:
    """Web addresses in what the viewer is told to do or read (action, caption, script) that lead nowhere: 29 Nov the
    Indonesia post sent people to 'investment.go.ke' for trade pact details. Only checked when drafting on GitHub."""
    if not VERIFY_LINKS:
        return []
    text = " ".join([str(post.get("action") or ""), str(post.get("caption") or "")] + [str(b) for b in post.get("beats") or []])
    urls = dict.fromkeys(u.rstrip(".") for u in URL.findall(text))
    return [u for u in urls if link_dead(u if u.lower().startswith("http") else "https://" + u)]


_NUMBER = r"(?:\*\d{2,5}(?:\*\d+)*#|(?:\+?254|0)\d{2,3}(?:[ -]?\d{3}){1,2}\d?|\d{3,6})"
# a number people are told to ring or text: a USSD code, a full phone number, or a short code after a calling word
PHONE = re.compile(r"\*\d{2,5}(?:\*\d+)*#"
                   r"|(?<![\w.,])(?:\+?254|0)\d{2,3}(?:[ -]?\d{3}){1,2}\d?\b"
                   r"|\b(?:hotline|toll[- ]?free|helpline|call(?:ing)?|dial|sms|text|whatsapp)\b[^.?!\n]{0,40}?(?<![\w.,])"
                   + _NUMBER + r"(?![\w%])", re.I)
# money, a share or a measured amount: "Sh8.42 billion", "2.75%", "Sh6,000", "13.5 trillion"
FIGURE = re.compile(r"(?<![\w.])(?P<cur>(?:K?Sh|KES|US\$|\$)\.?\s?)?(?P<n>\d[\d,]*(?:\.\d+)?)"
                    r"(?P<unit>\s?(?:%|per ?cent|bn|billion|million|trillion)|m\b)?", re.I)
NOT_FIGURES = re.compile(r"\b(?:19|20)\d{2}(?:/\d{2,4})?\b|\b\d{1,2}[:.]\d{2}\s?(?:am|pm)\b|\b\d{1,2}(?:st|nd|rd|th)\b|"
                         r"\b\d{1,2}\s?(?:am|pm)\b", re.I)


def reports_text(post: dict) -> str:
    """What the post's reports state, as far as the system holds it: their headlines, the quotes read from them, a
    breaking story's headline, and a series post's material."""
    parts = [str(x.get("title") or "") for x in post.get("source_links") or [] if isinstance(x, dict)]
    parts += [f"{q.get('text', '')} {q.get('context', '')}" for q in post.get("quotes") or [] if isinstance(q, dict)]
    if isinstance(post.get("breaking"), dict):
        parts.append(str(post["breaking"].get("title") or ""))
    m = post.get("material") if isinstance(post.get("material"), dict) else {}
    parts += [str(m.get(k) or "") for k in ("title", "fact", "name")]
    parts.append(str((m.get("kenya") or {}).get("title") or "") if isinstance(m.get("kenya"), dict) else "")
    return " ".join(parts)


def loose_phones(post: dict) -> list[str]:
    """Phone numbers, short codes and USSD codes the viewer is told to use that are in none of the post's reports.
    29 Nov: an auto-approved post sent SHA complaints to "the Ministry of Health hotline 719", the outbreak line;
    SHA's line is 147. The writer sees headlines only, so a number it adds comes from its memory: in W45-W48 eleven
    news posts carried one and six went out or were approved. A wrong number cannot be seen by opening a page."""
    said = " ".join([str(post.get("action") or ""), str(post.get("caption") or "")] + [str(b) for b in post.get("beats") or []])
    have = re.sub(r"[\s-]", "", reports_text(post))
    out = []
    for m in PHONE.finditer(said):
        number = re.search(_NUMBER + r"$", m.group(0))
        if number and re.sub(r"[\s-]", "", number.group(0)) not in have:
            out.append(number.group(0).strip())
    return list(dict.fromkeys(out))


def loose_figures(post: dict) -> list[str]:
    """Money, shares and measured amounts in a news post that none of its reports give (their headlines and quotes).
    29 Nov: "workers pay 2.75% of monthly wages" was the headline on screen, and no report the system held said it.
    Plain counts ("47 counties", "three officials") and dates are left alone: in W45-W48 this rule alone would have
    held 2 of 134 news posts, so it costs a rewrite only where a figure came from nowhere."""
    if not post.get("hot") or not post.get("source_links"):
        return []
    import material
    norm = lambda s: s.replace(",", "").rstrip(".")
    have = {norm(m.group("n")) for m in FIGURE.finditer(reports_text(post) + " " + str(post.get("when") or ""))}
    said = " ".join(str(post.get(k) or "") for k in ("line", "fact", "message", "impact", "action", "caption"))
    said += " " + " ".join(str(b) for b in post.get("beats") or [])
    said = NOT_FIGURES.sub(" ", material.DATE.sub(" ", PHONE.sub(" ", said)))
    out = []
    for m in FIGURE.finditer(said):
        n = norm(m.group("n"))
        if (m.group("cur") or m.group("unit") or "." in n) and n not in have:
            out.append(((m.group("cur") or "") + m.group("n") + (m.group("unit") or "")).strip())
    return list(dict.fromkeys(out))


def source_problem(post: dict) -> str:
    """Why the post's source can't be checked by a reader ('' when it can)."""
    text = " ".join(str(post.get(k) or "") for k in ("source", "claim_source"))
    if post.get("source_links"):
        loose = unbacked_sources(post)
        if loose:
            return (f"source names '{loose[0][:60]}' but no collected report or record backs it: cite its headline id "
                    "(n3) or its exact web address, or leave it out")
        if VERIFY_LINKS:
            dead = [u for u in URL.findall(text) if not link_opens(u if u.lower().startswith("http") else "https://" + u)]
            if dead:
                return f"source link does not open ({dead[0][:80]}): use a real page or a headline id"
        return ""
    urls = URL.findall(text)
    if urls:
        if VERIFY_LINKS:
            dead = [u for u in urls if not link_opens(u if u.lower().startswith("http") else "https://" + u)]
            if dead:
                return f"source link does not open ({dead[0][:80]}): use a real page or a headline id"
        return ""
    if STATUTE.search(text):
        return ""
    return ("source must be a headline id (n3), the exact web address of the official record, or a named Act; "
            "a description like 'county reports' can't be checked")


# Words most Kenyans don't use: the reader must get the post in one look. Each has a plain way to say it.
JARGON = {"procurement": "buying goods and services", "procurements": "purchases", "fiscal": "budget / money",
          "expenditure": "spending", "disbursement": "paying out", "disbursed": "paid out", "allocation": "money set aside",
          "appropriation": "money approved by Parliament", "nominal gdp": "the size of the economy",
          "macroeconomic": "the economy", "remittances": "money sent home from abroad", "stakeholders": "the people affected",
          "mitigate": "reduce", "jurisdiction": "area", "pending bills": "money owed to suppliers",
          "accrued": "added up", "arrears": "money still owed", "devolved functions": "county duties",
          "liquidity": "cash", "incumbent": "the current holder", "plenary": "the full House", "quorum": "enough members"}


# American words Kenyans don't use: Kenyan English uses British forms.
AMERICAN = {"gas price": "fuel price", "gas prices": "fuel prices", "gasoline": "fuel", "cell phone": "phone",
            "cellphone": "phone", "apartment": "flat / house", "apartments": "flats / houses", "mom": "mum",
            "favor": "favour", "center": "centre", "centers": "centres", "labor": "labour", "neighbor": "neighbour",
            "neighbors": "neighbours", "color": "colour", "honor": "honour", "defense": "defence",
            "traveling": "travelling", "canceled": "cancelled", "program": "programme", "programs": "programmes",
            "sidewalk": "pavement", "highway": "road / highway is fine for Thika Superhighway only", "truck": "lorry"}


def jargon(text: str) -> list[str]:
    """Hard words in the text, each with its plain replacement."""
    low = text.lower().replace("*", "")
    hard = [f"'{w}' (say: {plain})" for w, plain in JARGON.items() if re.search(rf"\b{re.escape(w)}\b", low)]
    us = [f"'{w}' (Kenyan English: {k})" for w, k in AMERICAN.items()
          if re.search(rf"\b{re.escape(w)}\b", low)]
    return hard + us


QUOTE_BEAT = re.compile(r"^\s*([^:“\"]{2,60}?):\s*[“\"]([^“”\"]+)[”\"]\s*\.?\s*$")


def quote_beat(line: str) -> tuple[str, str] | None:
    """A beat that delivers someone's words: 'Speaker: “exact words”' → (speaker, words)."""
    m = QUOTE_BEAT.match(str(line or "").replace("*", ""))
    return (m.group(1).strip(), m.group(2).strip()) if m else None


def fragment(line: str) -> str:
    """Why a Reel beat reads as a fragment or a meme caption ('' when it is a proper sentence). Our readers are
    informed; half-sentences and trailing dots read as careless."""
    text = line.replace("*", "").strip()
    if "..." in text or "\u2026" in text:
        return "trails off with dots"
    if FRAGMENT_START.search(text):
        return f"opens with '{FRAGMENT_START.search(text).group(1)}' (a fragment that leans on the line before)"
    if len(text.split()) < 4:
        return "is under four words"
    if not re.search(r"[.?!:]['\"”’]?$|\d$|[A-Za-z]$", text):
        return "has no proper ending"
    if re.search(r"\?\s+\S", text):
        return "is a teaser question followed by its answer"
    return ""


def _ours(text: str) -> str:
    """Our own words only: what a speaker said, inside quotation marks, is theirs (we never reword a quote)."""
    return re.sub(r"[“\"][^“”\"]{3,}[”\"]", " ", str(text or ""))


def check(post: dict) -> Report:
    rep = Report(post.get("id", "?"))
    tpl = post.get("template")
    if tpl not in SCHEMAS:
        rep.errors.append(f"unknown template '{tpl}'")
        return rep
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,60}", str(post.get("id", ""))):
        rep.errors.append("id must be lowercase letters, digits and dashes")

    for f, limit in SCHEMAS[tpl].items():
        v = post.get(f)
        if f == "credit" and tpl == "tazama" and post.get("rights_kind") in {"owner", "own"} and not v:
            continue   # your own clip carries no credit
        if not isinstance(v, str) or not v.strip():
            rep.errors.append(f"missing field '{f}'")
        elif len(v) > limit:
            rep.errors.append(f"'{f}' is {len(v)} chars (max {limit})")
    for f, (lo, hi, each) in LISTS.get(tpl, {}).items():
        v = post.get(f)
        if not isinstance(v, list) or not (lo <= len(v) <= hi):
            rep.errors.append(f"'{f}' needs {lo}-{hi} items")
            continue
        for i, item in enumerate(v):
            if len(str(item)) > each:
                rep.errors.append(f"'{f}[{i}]' is {len(str(item))} chars (max {each})")
    for f, allowed in CHOICES.get(tpl, {}).items():
        if post.get(f) not in allowed:
            rep.errors.append(f"'{f}' must be one of {sorted(allowed)}")

    if tpl == "vichekesho":
        _check_comic(post, rep)
    if tpl in STREET:
        import mtaa
        errs, warns = mtaa.check(post)
        rep.errors += errs
        rep.warnings += warns
    sym = post.get("symbol")
    if sym:
        import symbols
        if sym not in symbols.SYMBOLS:
            rep.errors.append(f"unknown symbol '{sym}' (choose from symbols.py)")
    if len(str(post.get("message") or "")) > 120:
        rep.errors.append(f"'message' is {len(str(post.get('message')))} chars (max 120)")
    q = str(post.get("photo_query") or "")
    if q:
        if len(q) > 60:
            rep.errors.append(f"'photo_query' is {len(q)} chars (max 60)")
        critical = tpl in {"money", "straight", "spotlight"} or post.get("series") in CIVIC_SERIES
        if critical and re.search(r"\b(face|faces|portrait|selfie|man|woman|men|women|people|person|crowd|girl|boy)\b", q.lower()):
            rep.errors.append("photo_query on this post must show a scene, place or object, not people")
        if re.search(r"\b(logo|brand)\b", q.lower()):
            rep.errors.append("photo_query must not ask for logos or brands")
    if post.get("track") and not re.fullmatch(r"[\w .-]{3,80}\.(mp3|wav|m4a)", str(post["track"])):
        rep.errors.append("'track' must be a file name from content/music/tracks.json")
    pp = str(post.get("person_photo") or "")
    if pp:
        if tpl not in PERSON_PHOTO_TEMPLATES:
            rep.errors.append("real photos of people only on Put Us On, Set It Straight, Follow the Money and Cap or No Cap posts")
        if tpl != "spotlight" and not 4 <= len(str(post.get("person_role") or "").strip()) <= 60:
            rep.errors.append("a public figure's photo needs `person_role`: their public office (max 60 chars)")
        if tpl != "spotlight" and len(str(post.get("source") or "").strip()) < 8:
            rep.errors.append("a post naming a public office holder needs a `source` for every fact")
        if pp.startswith("people/"):
            if len(str(post.get("photo_rights") or "").strip()) < 8:
                rep.errors.append("person_photo needs `photo_rights`: who gave permission, or the press-kit link")
        elif not pp.startswith("commons:"):
            rep.errors.append("person_photo must be 'people/<file>' (with photo_rights) or 'commons:File:<name>'")
    if tpl == "straight":
        # Target the claim, never the person: say where it was said, quote it, answer with sourced facts.
        if len(str(post.get("claim_source", "")).strip()) < 8:
            rep.errors.append("Set It Straight needs `claim_source`: where exactly the claim was said")
        pass
    # Public conduct, never name-calling: we say what the record says, we don't call anyone names
    if re.search(r"\b(he|she|they|governor|senator|minister|cs|mp|mca|president|official)s? (is|are|was|were) (a |an )?"
                 r"(liar|liars|fool|fools|clown|clowns|idiot|idiots|fraud|frauds|thief|thieves|criminal|criminals|crook|crooks|corrupt)\b",
                 _all_text(post).lower()):
        rep.errors.append("criticise the conduct, not the person: say what the record shows (audit, ruling, charge), no name-calling")
    if re.search(r"\b(stole|looted|embezzled|thief|thieves|corrupt|kickback|bribe[ds]?)\b", _all_text(post).lower()):
        rep.warnings.append("serious allegation words: attribute them to the record ('the Auditor-General found', "
                            "'charged with', 'the court ruled') and keep the source in `source`")
    if tpl == "pov":
        cast = post.get("cast")
        if not isinstance(cast, list) or not 1 <= len(cast) <= 3:
            rep.errors.append("'cast' needs 1-3 characters")
        else:
            for c in cast:
                if not isinstance(c, dict) or c.get("who") not in COMIC_CAST:
                    rep.errors.append(f"pov cast: unknown character {c!r}")
                elif c.get("who") != "jua" and c.get("pose", "stand") not in COMIC_POSES:
                    rep.errors.append(f"pov cast: unknown pose '{c.get('pose')}'")

    text = _all_text(post)
    low = text.lower()
    _check_nicknames(post, rep)
    _check_hook(post, rep)
    _check_closer(post, rep)
    _check_accusation(post, rep)
    if tpl in PHOTO_FIRST and not (post.get("photo_query") or post.get("photo") or post.get("person_photo")):
        (rep.errors if tpl == "sauti" else rep.warnings).append("no photo: add a `photo_query` (a real Kenyan scene); visuals carry the post")
    if str(post.get("line", "")).count("*") % 2 or any(str(post.get(f, "")).count("*") % 2 for f in ("title", "thing", "truth", "claim", "headline", "question", "topic")):
        rep.errors.append("unbalanced *marker*: wrap the words to highlight in a pair of asterisks")
    # "vote for <Name>" is campaigning; "vote for six offices" is civic education
    m = re.search(r"\b[Vv]ote (for|against) (?!(?:the|your|a|an|all|every|each|whoever|who|six|five|leaders?|candidates?|offices?|"
                  r"positions?|people|someone|anyone)\b)([A-Z][a-z]+)", _all_text(post) + " " + str(post.get("caption", "")))
    if m:
        rep.errors.append(f"banned topic: party-campaigning ('vote {m.group(1)} {m.group(2)}'): we inform, we never tell people who to vote for")
    # our own polls are about issues and records, never candidate preference (see POLLS in draft.py)
    poll_text = " ".join([str(post.get("question", ""))] + [str(o) for o in post.get("options") or []])
    if tpl == "glasspoll" and re.search(r"\b(who|nani|which (candidate|leader|party))\b.{0,40}\b(vote|kura|win|shinda|president|rais|"
                                        r"2027|deserves?|should lead|best (leader|candidate))", poll_text, re.I):
        rep.errors.append("candidate-preference poll: we never run 'who will you vote for / who will win' polls; "
                          "ask about an issue or a leader's record, and report professional polls with their method")
    if "message" in post and not post.get("n") and tpl not in {"tazama", "cover"}:   # the weekly fairness count needs both
        for f in ("side", "tone"):
            if not post.get(f):
                rep.errors.append(f"no `{f}`: every post says {'side: government, opposition, both or none' if f == 'side' else 'tone: credit, criticism or explainer'}")
    world = (post.get("material") or {}).get("kind") == "future" if isinstance(post.get("material"), dict) else False
    if "message" in post and not post.get("n") and tpl in W5_TEMPLATES - {"kumbuka", "tazama"} and not world:
        imp = str(post.get("impact") or "").strip()
        if not imp:
            rep.errors.append("no `impact`: say in one sentence what this changes for an ordinary Kenyan (pocket, services, rights, safety or vote)")
        elif len(imp) > 140:
            rep.errors.append(f"'impact' is {len(imp)} chars (max 140)")
        elif re.search(r"\b(affects (all|every)|all of us|everyone|every kenyan)\b", imp, re.I) and not re.search(r"\d", imp):
            rep.errors.append("'impact' is vague: name who is affected and how, with a number if the record has one")
    # a post written days before its slot can't say "today": it would be wrong the day it goes out
    if not post.get("hot") and tpl in {"sauti", "straight", "promise", "money", "scorecard", "glasspoll", "usiibiwe", "kumbuka"}:
        stamp = " ".join(str(post.get(k) or "") for k in ("message", "impact", "caption", "line", "headline", "fact",
                                                           "reality", "hook", "question", "title", "sub"))
        m = re.search(r"\b(today|tonight|yesterday|tomorrow|this (morning|afternoon|evening)|just now|hours ago)\b", stamp, re.I)
        if m:
            rep.errors.append(f"'{m.group(0)}': this post goes out days after it is written; use the date (e.g. 'on 14 Oct') instead")
    if len(str(post.get("event_query") or "")) > 60:
        rep.errors.append("'event_query' is over 60 characters: name the person and the occasion, 2-5 words")
    if post.get("side") is not None and post.get("side") not in {"government", "opposition", "both", "none"}:
        rep.errors.append("'side' must be government, opposition, both or none")
    if post.get("tone") is not None and post.get("tone") not in {"credit", "criticism", "explainer"}:
        rep.errors.append("'tone' must be credit, criticism or explainer")
    # who, where, when: every new civic post says who did it (office + name), where, and when (shown on the design)
    if "message" in post and not post.get("n") and tpl in W5_TEMPLATES:
        when = post.get("when") or (post.get("date") if tpl == "kumbuka" else None)
        for f, v, cap in (("who", post.get("who"), 60), ("where", post.get("where"), 24), ("when", when, 20)):
            if not str(v or "").strip():
                rep.errors.append(f"no `{f}`: say {dict(who='who did it (office and name)', where='where (county, town or national)', when='when (the date, or the deadline)')[f]}")
            elif len(str(v)) > cap:
                rep.errors.append(f"'{f}' is {len(str(v))} chars (max {cap})")
    # every new post tells Kenyans the one best thing to do (launch posts predate the rule: they carry no `message`)
    if "message" in post and not post.get("n") and tpl not in {"glasspoll", "cover", "tazama"}:
        act = str(post.get("action") or "").strip()
        if not act:
            rep.errors.append("no `action`: tell Kenyans the one best thing to do (where, how, by when)")
        elif len(act) > 90:
            rep.errors.append(f"'action' is {len(act)} chars (max 90)")
        elif re.fullmatch(r"(stay (informed|woke|alert)|be aware|share your thoughts|let us know)\.?", act, re.I):
            rep.errors.append("`action` is vague: give the concrete step (where, how, by when)")
    # no listicle numbering ("5 things", "3 reasons", "1/5"): it reads like a content farm
    m = re.search(r"\b(\d+|three|four|five|six|seven|ten) (things|reasons|ways|facts|signs|lessons|tips|truths)\b|(?<![\d.])\b\d/\d\b(?![\d.])",
                  text + " " + str(post.get("caption", "")), re.I)
    if m and tpl not in {"kesho", "cover"}:
        rep.errors.append(f"numbered listicle ('{m.group(0)}'): say the points, don't count them")
    # urgent, never shouty: capitals, stacked "!", BREAKING-style labels and alarm emojis read as clickbait
    # (a chart's song titles are the artists' own spelling, "SLICK", and its time says EAT: data, not our voice)
    loud = _shouting([text, str(post.get("caption", ""))]) if tpl != "chart" else ""
    if loud:
        rep.errors.append(f"shouting reads as clickbait: {loud} (let the numbers carry the urgency)")
    # stock Swahili and slang fillers are the loudest "AI wrote this" tell: none of them, ever
    fillers = [f for f in SWAHILI_FILLERS if re.search(rf"(?<![\w]){re.escape(f)}(?![\w])", low)]
    if tpl in STREET:   # a street scene speaks Sheng; it reads generated only when every line leans on a filler
        if len([f for f in fillers]) > 2:
            rep.warnings.append(f"many stock fillers ({', '.join(fillers)}): keep the ones a real person would type")
        fillers = []
    if fillers:
        rep.errors.append(f"filler slang reads generated: {', '.join(fillers)} (say it in plain English)")
    puff = PUFFERY.search(text + " " + str(post.get("caption", "")))
    if puff and tpl not in {"kesho", "cover"}:
        rep.errors.append(f"filler/puffery ('{puff.group(0)}'): replace it with a specific fact from the material")
    if tpl == "tazama":   # someone else's clip: only with a recorded right to use it
        if post.get("rights_kind") not in {"permission", "own", "quote", "owner"}:   # owner: sent by the owner, who vouches for it
            rep.errors.append("clip without a recorded right to use it (sent by the owner / permission / ours / short news quote)")
        if not 1 <= len(post.get("hook") or []) <= 2 or not 2 <= len(post.get("verdict") or []) <= 4:
            rep.errors.append("Tazama Hii needs 1-2 hook beats and 2-4 verdict beats")
        win = post.get("clip_window")
        cap = {"quote": 8.0}.get(post.get("rights_kind"), 40.0)
        if win and win[1] - win[0] > cap + 0.01:
            rep.errors.append(f"clip excerpt is {win[1] - win[0]:.1f}s (max {cap:.0f}s for this kind of clip)")
    if tpl == "scorecard":
        checks = post.get("checks")
        if not isinstance(checks, list) or not 3 <= len(checks) <= 5:
            rep.errors.append("'checks' needs 3-5 tests")
        else:
            for i, c in enumerate(checks):
                if not isinstance(c, dict) or c.get("result") not in {"pass", "fail", "unclear"}:
                    rep.errors.append(f"checks[{i}] must be an object {{\"test\": ..., \"result\": \"pass|fail|unclear\", "
                                      f"\"note\": the evidence}}, not a plain string")
                elif not 3 <= len(str(c.get("test", ""))) <= 40 or not 3 <= len(str(c.get("note", ""))) <= 80:
                    rep.errors.append(f"checks[{i}]: `test` max 40 chars and `note` max 80 chars, both required")
    if tpl == "kenya":
        q = str(post.get("photo_query") or "")
        if "kenya" not in q.lower():
            rep.errors.append("Kenya showcase: `photo_query` must name the place or project and include 'Kenya'")
        place_words = {w.lower() for w in re.findall(r"[A-Za-z']{4,}", str(post.get("place") or ""))}
        if place_words and not place_words & {w.lower() for w in re.findall(r"[A-Za-z']{4,}", q)}:
            rep.errors.append("Kenya showcase: `photo_query` must name the same place as `place`")
    hard = jargon(_ours(" ".join(str(post.get(k) or "") for k in ("line", "message", "headline", "title", "promise", "reality",
                                                                   "what", "why", "truth", "fact")) + " " + " ".join(map(str, post.get("beats") or []))))
    if hard and tpl != "tazama":
        rep.errors.append("use everyday words Kenyans use: " + "; ".join(hard[:4]))
    beats = post.get("beats")
    if beats is not None:
        if not isinstance(beats, list) or not 3 <= len(beats) <= (6 if tpl == "tazama" else 5):
            rep.errors.append("'beats' (the Reel script) needs 3-5 sentences")
        else:
            for i, b in enumerate(beats):
                words = len(str(b).replace("*", "").split())
                said = quote_beat(b) if isinstance(b, str) else None
                if said:   # someone's exact words: they get more room, and their sentence form is theirs
                    if len(b.replace("*", "")) > 170 or words > 26:
                        rep.errors.append(f"beats[{i}] is too long: a quote line holds at most 24 of the speaker's words")
                    continue
                if not isinstance(b, str) or len(b.replace("*", "")) > 72 or words > 12:
                    rep.errors.append(f"beats[{i}] is too long: max 12 words / 72 characters")
                elif str(b).count("*") % 2:
                    rep.errors.append(f"beats[{i}]: unbalanced *marker*")
                elif tpl != "tazama":
                    problem = fragment(str(b))
                    if problem:
                        rep.errors.append(f"beats[{i}] {problem}: write each beat as a complete, plain sentence")
    elif tpl in REEL_FIRST:
        rep.warnings.append("no `beats`: the Reel falls back to the animated card (write 3-6 punchy lines)")
    if tpl == "promise" and len(str(post.get("measure") or "")) > 16:
        rep.errors.append("'measure' is over 16 chars (e.g. '0 of 6', '12%')")
    for w in BLOCK:
        if re.search(rf"(?<![a-z']){re.escape(w)}(?![a-z'])", low):
            rep.errors.append(f"not clean for everyone: '{w}'")
    for topic, pattern in BANNED_TOPICS.items():
        if re.search(pattern, low):
            rep.errors.append(f"banned topic: {topic}")
    for w in NEVER_WORDS:
        if re.search(rf"(?<![a-z]){re.escape(w)}", _ours(low)):
            rep.errors.append(f"sounds AI-written: '{w}' (say it the way a Kenyan would)")
    if post.get("hot") or post.get("quotes"):   # a news post's quotes are the speakers' exact words, from the report
        import quotes
        said = quotes.problem(" ".join(map(str, post.get("beats") or [])) + " " + str(post.get("caption") or ""),
                              post.get("quotes") or [])
        if said:
            rep.errors.append(f"quote: {said}")
    if "\u2014" in _ours(text) or " \u2013 " in _ours(text):
        rep.errors.append("sounds AI-written: em dash; use a full stop or a comma")
    countdown = re.search(r"\b(\w+|\d+)\s+(days?|hours?|weeks?)\s+(left|to go|remaining)\b", _ours(low))
    if countdown and not post.get("hot"):   # written days ahead, a countdown is wrong when it goes out (19 Nov)
        rep.errors.append(f"'{countdown.group(0)}' will be wrong on the day this goes out: give the date instead")
    if re.search(TRIBE_TALK, low) and tpl not in CALLOUT_TEMPLATES:
        rep.errors.append("tribe only comes up when we call out divisive politics (Set It Straight, Sauti, Promise Tracker)")
    problem = community_problem(text, tpl)
    if problem:
        rep.errors.append(problem)

    caption = post.get("caption", "")
    if caption:
        tags = re.findall(r"#[A-Za-z]\w*", caption)
        bad = [t for t in tags if PARTISAN_TAG.search(t) or POLITICIAN_TAG.search(t)]
        if bad:
            rep.errors.append(f"hashtag is a politician's PR or a personal insult ({', '.join(bad)}): never our tags")
        if len(tags) > 3:
            rep.errors.append(f"caption has {len(tags)} hashtags (max 3)")
        if len(caption) > 2000:
            rep.errors.append("caption over 2,000 characters")
    elif tpl not in {"avatar", "banner"}:
        rep.warnings.append("no caption yet")
    if caption and not re.search(r"\b(send|share|tag|save|comment|reply|vote|drop|tell|forward|screenshot|compare)\b", caption.lower()):
        rep.warnings.append("caption has no send/share/save call: sends and saves drive reach")

    # Civic content: systems and money, never accusations against a named person
    if tpl == "money" or post.get("series") in CIVIC_SERIES or any(c.get("who") == "ahadi" for p in post.get("panels", []) or [] for c in (p.get("left") or {}, p.get("right") or {})):
        if not post.get("source"):
            rep.errors.append("civic post needs a `source` (report, audit, study)")
        names = {m for m in re.findall(r"\b(?:[A-Z][a-z]{2,}\s){1,2}[A-Z][a-z]{2,}\b", text)
                 if m not in SAFE_NAMES and not set(m.split()) & NOT_NAMES}
        # The rule is "never an accusation against a named person". A company spokesperson quoted on fares is not one;
        # on 26 Nov "Easy Coach" and "National November" held a Money post scoring 8.3. Names are flagged only
        # where the post also carries an allegation.
        if names and CRIME_WORDS.search(text):
            rep.warnings.append(f"possible named person(s) beside an allegation: {', '.join(sorted(names))}. "
                                "Civic posts target systems, not people.")
    if (tpl in SOURCE_CHECKED or post.get("series") in CIVIC_SERIES) and post.get("source") \
            and "rehearsal sample" not in str(post.get("source")).lower():
        problem = source_problem(post)
        if problem:
            rep.errors.append(problem)
    for u in dead_links(post):
        rep.errors.append(f"points people to {u[:80]}, which does not open: give a page that exists or leave it out")
    # (only where the system holds what the post was written from: a news post, its reports, or a series' material.
    # The launch posts in content/posts.json were researched by hand from the official pages they name.)
    built_on_reports = post.get("hot") or post.get("source_links") or isinstance(post.get("material"), dict)
    for n in (loose_phones(post)[:1] if built_on_reports else []):
        rep.errors.append(f"gives the number {n}, which is in none of this post's reports: name the office people "
                          "should go to and leave the number out")
    for f in loose_figures(post)[:1]:
        rep.errors.append(f"'{f}' is in none of this post's reports (their headlines and what people said in them): "
                          "use only the figures they give")
    if tpl in FACT_TEMPLATES and not post.get("source"):
        rep.warnings.append("states facts but has no `source`; verify before approving")
    if re.search(r"\b(19|20)\d{2}\b|\d+%|\bksh\s?\d", low) and not post.get("source"):
        rep.warnings.append("contains a year, % or amount with no `source`")
    series_rules(post, rep)
    return rep


PRICE_SERIES, MYTH_SERIES = {"The Real Price", "Guess the Price"}, {"Myth or Fact"}
PRICE_WORDS = re.compile(r"\b(price|prices|priced|cost|costs|costlier|cheaper|sh\s?\d|ksh|unga|maize|flour|fuel|petrol|"
                         r"diesel|kerosene|fares?|rent|fees?|tariffs?|sugar|bread|milk|cooking gas|lpg|electricity|tokens|"
                         r"bundles?|inflation|cpi|exchange rate|shilling|dollar)\b", re.I)
RUMOUR_WORDS = re.compile(r"\b(fake|false|hoax|rumou?rs?|misinformation|disinformation|fact.?check|debunk\w*|viral|"
                          r"not true|misleading|scam|warns?|alert|pesacheck|africa check|doctored|altered|fabricated|manipulated)\b", re.I)
OLD_NAMES = {"money": "Follow the Money", "straight": "Set It Straight", "glasspoll": "Your Say"}


def _reports(post: dict) -> str:
    """Only what we did not write ourselves: the real headlines behind the post, and a fact-checker's address."""
    src = str(post.get("source") or "")
    titles = [str(x.get("title", "")) for x in post.get("source_links") or [] if isinstance(x, dict)]
    return " ".join(titles + ([src] if re.search(r"pesacheck|africacheck|https?://", src, re.I) else []))


STOP_STEMS = {"kenya", "kenyan", "county", "counti", "govern", "nation", "nairob", "says", "after", "about", "their",
              "there", "which", "would", "could", "people", "public", "report", "this", "that", "with", "from", "have",
              "will", "they", "said", "what", "when", "more", "than", "over", "into", "news", "your", "were", "been",
              "only", "also", "just", "very", "most", "every"}


def _stems(text: str) -> set[str]:
    return {w[:6] for w in re.findall(r"[a-z0-9]{4,}", text.lower().replace(",", ""))} - STOP_STEMS


def story_mismatch(post: dict) -> str:
    """The linked report must be about the story the post tells (a headline id can resolve to the wrong item)."""
    titles = [str(x.get("title") or "") for x in post.get("source_links") or [] if isinstance(x, dict)]
    titles = [t for t in titles if t.strip()]   # a link with no headline has nothing to compare
    if not titles:
        return ""
    body = " ".join(str(post.get(k) or "") for k in ("line", "message", "headline", "title", "claim", "question",
                                                       "hook", "truth", "promise", "reality", "number", "unit", "what"))
    body += " " + " ".join(str(b) for b in post.get("beats") or [])
    if post.get("rows"):   # a list post (the searching Story): Google pairs each search with its own news
        return ""
    if len(_stems(" ".join(titles)) & _stems(body)) < 2:
        return ("the linked report is not about this story (" + titles[0][:80] + "): use the headline id of the "
                "report this post is really based on")
    return ""


def series_rules(post: dict, rep: "Report") -> None:
    """The everyday series stay true: prices only from a price report, myths only when the rumour is documented,
    phone numbers in scam posts always masked, the series named in the caption."""
    series, tpl = post.get("series") or "", post.get("template")
    angle = post.get("angle") or ""
    sender = str(post.get("sender") or "")
    if sender and len(re.findall(r"\d", sender.replace("+254", "", 1))) > 2:
        rep.errors.append("`sender` must be masked like +254 7XX XXX XXX: a real-looking number may belong to a real "
                          "person")
    if series in PRICE_SERIES or angle in {"real_price", "price_quiz"}:
        if not PRICE_WORDS.search(_reports(post)):
            rep.errors.append("the price must come from a report about that price (KNBS, EPRA, a newsroom's price "
                              "story); none of the linked sources is about a price. Pick an item whose price is in "
                              "the news list, or an official price list")
        if (series == "Guess the Price" or angle == "price_quiz") and post.get("beats"):
            last = str(post["beats"][-1]).lower()
            values = [re.sub(r"^[ab]\s*[:.)-]\s*", "", str(o).lower()).strip() for o in post.get("options") or []]
            if "answer" not in last or not any(v and v in last for v in values):
                rep.errors.append("Guess the Price: the LAST beat must reveal the answer with its price ('The answer "
                                  "is B: Sh160 for 2kg in Nairobi.')")
    if series in MYTH_SERIES or angle == "myth":
        if not RUMOUR_WORDS.search(_reports(post)):
            rep.errors.append("Myth or Fact needs proof the claim is really circulating: a fact-check (PesaCheck, "
                              "Africa Check) or a news report or official warning about the rumour. Never invent a "
                              "viral message")
    if tpl == "glasspoll" and re.search(r"\bwho (caused|started|is to blame|is responsible|provoked)\b|\bblame\b",
                                        str(post.get("question") or "") + " " + str(post.get("hook") or ""), re.I):
        rep.errors.append("never ask Kenyans to assign blame for violence, a clash or a crime: ask what should "
                          "happen next, or what a public office must do")
    rehearsal = str(post.get("source") or "").lower().startswith("rehearsal sample")   # mock weeks only, never posted
    if tpl == "scorecard" and not post.get("researched") and not rehearsal:
        rep.errors.append("The Chapter Six Test grades a real person, so it is written by hand from a researched "
                          "record, never drafted automatically")
    if tpl == "scorecard" and not post.get("source_links") and not rehearsal:
        rep.errors.append("The Chapter Six Test grades a real person: every check needs a newsroom or official report "
                          "about THIS leader's record (a headline id). The Constitution says what the test is, not how "
                          "they did; never grade without a report")
    if tpl == "promise" and not post.get("researched") and not rehearsal:
        rep.errors.append("A Promise Tracker post names a real promise and says it was not kept: a person researches "
                          "the promise and its source, the writer never drafts it")
    if tpl == "scorecard" and re.search(r"\b(leaders|officials|politicians|mps|governors|elected|everyone|all)\b",
                                        str(post.get("who") or ""), re.I):
        rep.errors.append("The Chapter Six Test measures ONE named leader or candidate (who = 'Firstname Lastname'), "
                          "never a group")
    import material
    wrong = material.numbers_problem(post)
    if wrong:
        rep.errors.append(wrong)
    mismatch = story_mismatch(post)
    if mismatch:
        rep.errors.append(mismatch)
    old = OLD_NAMES.get(tpl)
    flat = lambda t: re.sub(r"[^a-z]", "", t.lower())
    if tpl == "kenya" and series in {"Kenya at its best", "Built in Kenya"}:
        other = ({"Kenya at its best", "Built in Kenya"} - {series}).pop()
        said = " ".join(str(x) for x in [post.get("caption"), post.get("line"), *(post.get("beats") or [])])
        if flat(other) in flat(said):
            rep.errors.append(f"this post is '{series}': it must not call itself '{other}'")
    if series and old and series != old and flat(old) in flat(str(post.get("caption") or "")):
        rep.errors.append(f"the caption calls it '{old}': this post's series is '{series}'")


COMIC_CAST = {"shosh", "makanga", "mama_mboga", "boda", "student", "pro", "farmer", "creator", "techie", "ahadi", "jua"}
COMIC_POSES = {"stand", "wave", "point", "think", "cheer", "walk", "phone", "shrug", "sit"}
COMIC_BGS = {"jua", "pwani", "waridi", "maziwa", "ziwa"}  # light panels keep dark ink readable


def _check_comic(post: dict, rep: Report) -> None:
    panels = post.get("panels")
    if not isinstance(panels, list) or len(panels) != 3:
        rep.errors.append("'panels' needs exactly 3 panels")
        return
    for i, p in enumerate(panels, 1):
        if p.get("bg") not in COMIC_BGS:
            rep.errors.append(f"panel {i}: bg must be one of {sorted(COMIC_BGS)}")
        slots = []
        for side in ("left", "right"):
            c = p.get(side)
            if not c:
                continue
            if c.get("who") not in COMIC_CAST:
                rep.errors.append(f"panel {i} {side}: unknown character '{c.get('who')}'")
            if c.get("who") != "jua" and c.get("pose", "stand") not in COMIC_POSES:
                rep.errors.append(f"panel {i} {side}: unknown pose '{c.get('pose')}'")
            if c.get("say"):
                slots.append("a" if side == "left" else "b")
                if len(c["say"]) > 80:
                    rep.errors.append(f"panel {i} {side}: 'say' is {len(c['say'])} chars (max 80)")
            if c.get("sms"):
                slots.append("b" if side == "left" else "a")
                if len(c["sms"]) > 90:
                    rep.errors.append(f"panel {i} {side}: 'sms' is {len(c['sms'])} chars (max 90)")
        if len(slots) != len(set(slots)):
            rep.errors.append(f"panel {i}: two bubbles would overlap (one speech + one SMS max, from different sides)")
        if not p.get("left") and not p.get("right"):
            rep.errors.append(f"panel {i}: empty")
    if not rep.errors:  # geometry: measured with the real font, so a panel that can't fit fails here, not on render
        try:
            import render
            render.comic_layout(panels, 1080, 0)
        except ValueError as e:
            rep.errors.append(str(e))


def check_all(posts: list[dict]) -> list[Report]:
    reports = [check(p) for p in posts]
    ids = [p.get("id") for p in posts]
    for r in reports:
        if ids.count(r.id) > 1:
            r.errors.append("duplicate id")
    return reports


def main() -> int:
    path = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).parent / "content" / "posts.json")
    posts = json.loads(path.read_text(encoding="utf-8"))["posts"]
    reports = check_all(posts)
    bad = 0
    for r in reports:
        mark = "✓" if r.ok else "✗"
        print(f"{mark} {r.id}")
        for e in r.errors:
            print(f"    ERROR   {e}")
        for w in r.warnings:
            print(f"    warning {w}")
        bad += not r.ok
    print(f"\n{len(reports) - bad}/{len(reports)} passed")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
