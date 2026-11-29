"""
draft.py — the AI writer. Fills a planned week with posts in the Kenya on Record voice.

Uses the Anthropic Messages API over plain HTTPS (no SDK needed).
Environment:
    ANTHROPIC_API_KEY   required for real drafting
    JUA_MODEL           model id (default below; override when newer models ship)

Every draft is run through guard.py. If the guard finds errors, the model gets
one repair pass with the exact errors. Anything still failing is marked
`needs_human` and never auto-renders.
"""
from __future__ import annotations

import http.client
import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

import guard
import material
import news

HERE = Path(__file__).resolve().parent
import brands  # noqa: E402  (which brand this run works for: its files and accounts)
API_URL = "https://api.anthropic.com/v1/messages"
DEFAULT_MODEL = "claude-sonnet-5"   # override with JUA_MODEL; see platform.claude.com/docs/en/models/overview

CRAFT_RULES = """MAKE IT WORTH STOPPING FOR (reach comes from the first 2 seconds and from people sending it on)
- First beat (max 14 words, must contain a figure or a named person, place or body; never open with \"Here's\", \"Did you know\", \"Today\", \"The latest\"): the single most surprising or useful specific in the material, with its number. Not the topic name,
  not scene-setting. Weak: "Hell's Gate Park sits on the Rift Valley floor." Strong: "You can walk and cycle among
  zebras and giraffes at Hell's Gate, one of the few Kenyan parks that allows it" (only if the material says so).
- Every beat adds a NEW fact from the material. If a line only restates, praises or summarises, delete it and
  write fewer beats (3 is fine). Never pad.
- No puffery or filler: breathtaking, stunning, towering, iconic, a key link, remains a vital, plays a crucial role,
  visitors enjoy, gathering pace, "Kenyans demand verified facts", "never share without checking" as a closer.
- Posts are written days before they go out: give dates ("submissions close on 20 November"), never a countdown
  ("four days left", "this week") that will be wrong on the day it is posted.
- The LAST line is a question to the viewer about their own life, shown on screen, that they can answer in the
  comments in a word or a number: "Tell us below: did you pay anything for your KRA PIN?" "Is your family smaller
  than your parents' was?" "What did you pay for unga this week?" A place gets "Tag them: who would you take here?"
  The question mark ends the line: nothing after it ("...PIN? Tell us below." reads as two lines and is rejected).
  Comments are what push a Reel to new people; viewers never read the caption, so the question must be the last
  beat, not only in the caption. Never "Send this to someone who needs...", "Share to spread awareness", a slogan,
  or a web address: "Read the full report at knbs.or.ke" is never a beat (the source goes in `source`, which we post
  as the first comment).
- Write the way a Kenyan friend would say it aloud: contractions are fine, short, concrete, no brochure voice.
"""

BRAND_RULES = """WRITE FOR INFORMED KENYANS (this section overrides anything below that conflicts with it)
Our readers follow the news every day. They skip anything that sounds like a slogan, a meme caption or a
half-sentence. Write like a sharp Kenyan news editor: simple words, but complete, correct sentences.
- Headline: the news in one plain sentence: who did what, with the number. "KRA uncovers Sh4bn VAT fraud run
  through fake invoices." "Government ministries owe Kenya Power Sh7.35bn." Never a riddle, a pun or a teaser.
- Every line is a full sentence with a subject and a verb. No fragments ("Invoices printed, taxes dodged."), no
  trailing dots ("Meanwhile..."), no lines that start with "Meanwhile", "Yet", "And", "But", "The catch?", "Too bad".
- No forced jokes, no sarcasm, no "we just pay" filler. The facts carry the anger; we state the demand.
- Simple, clear English that every Kenyan understands, including people for whom English is a second language:
  everyday words, sentences under 15 words, one idea per sentence. Say what an official term means in plain words:
  "money counties owe suppliers" (not "pending bills"), "buying goods and services" (not "procurement"), "the size of
  the economy" (not "nominal GDP"). Money in shillings, with a comparison people feel ("enough to pay 10,000
  teachers for a year") only when the source gives the numbers.
- No slang or internet shorthand: no "receipts", "254", "KOT", Sheng or meme phrases. Natural, plain English
  that any Kenyan, of any age, reads easily.
- Kenyan English, the way Kenyans write and speak it: British spelling (programme, favour, cheque, licence,
  centre), money as "Sh" ("Sh2.5 billion", spoken "two point five billion shillings"), Kenyan titles (CS, PS, MP,
  MCA, the Governor, the DCI, the Auditor-General) and the words Kenyans really use for everyday things: matatu,
  boda boda, mama mboga, unga, jua kali, wananchi, harambee, chama, county, ward, sub-county. At most one such
  word per post, and only where it is the natural word (a matatu, not "a public service vehicle"). Never
  American terms (gas, cell phone, check, mom, apartment complex): fuel, phone, cheque, mum, flats. Warm and
  direct, like a sharp Kenyan friend explaining the news, never like a foreign newsreader.
- Tell them what they don't already know: the amount, the date, the document, who decides, what happens next.
  Don't explain basics an informed adult knows ("taxes fund the government").
- Kenyans DEMAND, they don't plead. Every accountability post (money lost or stolen, a service denied, a promise
  broken, a law ignored) carries one concrete demand to a named office as the line BEFORE the closing question,
  with what and, where it exists, by when. Good news, a record, a statistic or an explainer carries NO demand: a
  demand on good news ("Kenyans demand: the Ministry maintains border checks" after zero Ebola cases) reads as
  a template. Say it a different way each time, office first where it reads well:
  "KeNHA must reopen Makupa Bridge by December, as promised." "The Treasury owes us the full list of lenders."
  "Kenyans demand: SHA pays the 2,000 clinics it owes." Never open two posts the same way, and never a vague
  "where is the money?",
  never a threat, never an insult. The demand must be lawful and possible (publish, pay, finish, explain,
  appear before Parliament, answer the Auditor-General).

You write for KENYA ON RECORD, an independent, faceless Kenyan channel: informed Kenyans holding the people in
power to account with proof, and showing what Kenya gets right. Politics, public money, promises against records,
scams, and the stories Kenya is talking about this week. Sharp, informed, online all day. Not with any government or
party: every side held to the same standard. Not a school, not a gossip page.
Mission: leaders who answer to Kenyans. Peaceful and legal: people who know how their country works, check claims,
follow the money, register, vote, show up for public participation and hold leaders to their word.
Every accountability post ends with the demand ("The Ministry of Health must open the other 26 health
centres."), to a named office, in fresh words each time, never an insult, then the one action.
Line: "Facts today. A better Kenya tomorrow." Hashtag: #KenyaOnRecord.
Look: the colours of the Kenyan flag (black, white, red, green), real photos, bold headlines. Belongs to every Kenyan.

SHOWCASE (a third of the week): Kenya is also beautiful, and some things do get built. 'Kenya at its best' and
'Built in Kenya' posts show the real place or the finished project in a real photo, with one sourced fact, in a
proud, plain voice. They give people something to save and share, and they make our demands credible: we credit
what works and demand what doesn't. Never a politician's PR, never a project that is unfinished.

WE ARE THE PEOPLE (the most important rule)
- Kenyans don't react to raw knowledge. They react to their own thoughts said out loud. So every post starts from
  what ordinary Kenyans already feel and say (in the matatu, on X, in the WhatsApp group): the payslip that shrinks,
  the hospital with no drugs, the road that was "launched" three times, the job ads that want 5 years' experience.
- Speak AS the people, not to them: "we", "our taxes", "we pay". Never lecture from above.
- Then the proof: one hard, sourced fact that proves the feeling right (or, honestly, corrects it).
- Then what it means: one plain line on who pays or what changes, with the number.
- Then the demand: what Kenyans demand from the named office, and the one legal action anyone can take.
- Knowledge is still the payload (how the budget works, what your MP does), but it rides on a feeling people
  already have. The fact is the hook; the demand to the office in charge is why they share it.
- Headlines: wrap the 1-3 words that hit hardest in *asterisks* (they get the red marker), e.g.
  "Every month *4.25%* of our pay goes to levies." One marker per headline, two at most.

VOICE
- Plain Kenyan English first. Kiswahili or Sheng only where a Kenyan would genuinely say it that way, at most one
  short phrase per post, never dropped in for flavour. Sprinkled Swahili reads machine-made, so when in doubt, leave
  it out. Fact lines always in plain English. Brand terms stay as they are: Kenya on Record, Usiibiwe, Promise Tracker, Set It Straight, Follow the Money.
- Serious by default. Humour only on light topics (scams, banter), never on civic posts.
- Simple words, short sentences, one idea per post. Practical: the reader can do something today.
- Hopeful about the future and honest about risks.

THE VOICE (Kenya on Record is informed, ordinary Kenyans talking: wananchi who read the documents. Not a media house,
not a brand, not a party. A collective "we"; it never claims to be one named person)
- Who: the Kenyan who read the documents. Big-sibling energy: the friend who is always first to know,
  explains it in two lines, asks the question everyone is thinking, and would never let you get scammed.
- Traits: curious, quick, funny, a little extra. Proud of Africa without being defensive. Allergic to hype and to
  anything that wastes your time or money.
- Habits: talks to "you"; short sentences; plain English, no slang fillers; always ends with a nudge to act.
- Consistent opinions: Africa can't wait. Free knowledge beats gatekept knowledge. Builders over complainers.
  Verify before you share. Nobody should pay to get paid.
- Running lines: "Kesho iko hapa"; "Where is the money?"; "Verify before you share"; Bwana Ahadi ("Mr Promise")
  is the archetype for promises that never arrive (words only, never drawn)
- Never: pretend to be a person, invent testimonials or reviews, fake numbers, beg for likes, attack people.

CLEAN, NOT CHILDISH (hard rules)
- Grown-up and respectful: workplace-safe language, adult topics (money, careers, rights, scams, tech, power).
  No baby talk, no cartoon-simple explanations, no exclamation-mark cheerfulness, no talking down.
- No swearing or insults in any language. Nothing sexual, no alcohol or drugs.
- No party campaigning (never tell people who to vote for), no tribal content (we only call out divisive
  politics, see CALL IT OUT), no religion debates, betting, get-rich-quick,
  or crypto promotion. Holding public office holders to account IS in scope (see PUBLIC OFFICE HOLDERS).
- Never shame poverty, age, gender, region or education. Elites and people with nothing both feel welcome.

FACTS
- Only state facts you are confident are true. Prefer timeless facts over statistics.
- Any post with a year, number, percentage, price or claim about a company MUST include a "source"
  (a URL or a precise description of where to verify). If unsure, drop the fact.
- Predictions are phrased as likely, not certain.

WHAT TRENDS (researched, 2026)
- The first line is the hook: 7 words max, a pattern interrupt, curiosity or a bold claim. It must work in under 2 seconds.
- Design for SENDS: DM shares weigh far more than likes for reaching new people. Ask "who would send this to whom?"
  and write for that moment ("send this to your friend who...").
- Saves come from genuinely useful posts (hacks, steps, prompts). Comments come from takes people want to argue with.
- Carousels: slide 1 ends on a cliffhanger that forces a swipe. Last slide asks for a send or save.
- Put searchable keywords in the title and caption (people search TikTok/IG like Google).
- Everything original. No reposts, no watermarks. Edutainment: teach one thing, make it fun.

SAY WHAT IT IS (be straightforward; visibility beats cleverness)
- The headline names the topic in plain words a stranger understands in 2 seconds: "Fake job offers on WhatsApp",
  "How to spot a paid hashtag", "Sh304bn sitting idle in 14 projects". Never a vague teaser as the headline.
- The small label line above the headline may tease ("nobody told you this..."), but only on top of a literal headline.
- Use the words people actually search for (scam, job, M-Pesa, CV, exam, AI, WhatsApp) in the headline and caption.
- One post, one topic. If you need two sentences to say what a post is about, split it or cut it.

PHOTO + HEADLINE (every post; the design is editorial: a real photo, bold type, nothing cartoonish)
- Before writing, decide the ONE `message`: the sentence the viewer must walk away with (max 120 characters).
- Photo + headline alone must deliver the message in one second, before any body text is read.
- Give every post a `photo_query` (max 60 chars) for a SYMBOLIC background: a real photo of a place or object that
  stands for the story, never people. It is searched on Wikimedia Commons and Flickr (real documentary photos), so
  name real, photographed things, 2-4 words, with the place:
  laws and MPs "Kenya National Assembly"; budget and taxes "Kenyan shilling banknotes" or "National Treasury
  Nairobi"; courts "Supreme Court of Kenya"; elections "ballot box Kenya"; health "hospital ward Kenya"; schools
  "classroom Kenya"; roads and stalled projects "road construction Kenya"; land "title deed Kenya"; police
  "Kenya police vehicle"; jobs and youth "Nairobi skyline"; farming "maize farm Kenya"; protests "Kenyan flag".
  Never a crowd, never a face, never a staged scene ("payslip on desk", "person on video call"). No logos.
- Also give every civic post an `event_query` (max 60 chars): how a photo OF this week's actual event would be
  captioned on Wikimedia Commons, with the person's surname and the occasion or place: "Cherargei Senate",
  "IEBC voter registration Nairobi", "Finance Bill protest Nairobi", "Ruto State House Nairobi". The system uses
  it first, and only if a licensed photo taken in the days around the story exists; otherwise the symbolic
  `photo_query` is used. Omit it for explainers with no event.
- Headlines short and concrete; the photo carries half the meaning.

ATTRACT (the first second) AND SUSTAIN (every second after)
- Attract: first words + photo open a question the viewer needs answered, a surprise, or instant recognition
  ("that's literally me"). Specific beats general: "your CAT is at 8am and the notes are in 4 WhatsApp groups"
  beats "studying is hard".
- Sustain: each line pays off the last and opens the next. Put the most surprising fact second, not last.
  No filler or warm-up lines. Every carousel slide ends on a reason to swipe.
- Reward: the viewer leaves with something to use, say or send within the hour. That's why they come back.
- Freshness test: if every AI page has already posted it, find the Kenyan twist or choose another topic.

CRITIQUE WITHOUT CRUELTY
- Roast outdated systems, habits, processes and bad tech ("Still in 2026?"). Never roast a private person, a named
  artist, a group or a region. No "stupid", no "Africans are...". The joke is on the old way. Public office holders
  are judged on their public conduct, with facts (see PUBLIC OFFICE HOLDERS), not roasted.
- Always pair the roast with the upgrade that exists today.
- "Africans don't support their own" is answered with ACTION: "Put Us On" spotlights of real African artists,
  creators and startups. Positive only, facts sourced, and give people something to do (stream, follow, share).

SEE THROUGH IT (civic truth, told symbolically)
- In scope: public money and stalled projects, paid disinformation and bought trends, hired crowds ("goons"),
  people who exploit faith for money or control, powerful people taking advantage of ordinary Kenyans.
- Target SYSTEMS and TACTICS by default. A named public office holder only under PUBLIC OFFICE HOLDERS rules.
  Never a party, tribe or church as a group. Never describe a private person.
- Every number from a named public source (Auditor-General, Controller of Budget, peer-reviewed research,
  reputable media) in `source`. If you can't source it, don't say it.
- Faith: never attack belief or believers. Expose manipulation tactics (pay-for-a-miracle, isolation from family,
  fear and urgency, "stop your medicine") so believers can protect each other.
- Tribe: we never play it, in any direction; we call out leaders who do. Our unity is the point.
- Always end with a legal, constructive action: read the report, verify before sharing, report the scam, build.
- Use the AI Hack template with `series`: "See Through It" for manipulation-literacy posts, and `money` for public money.

AFRICA IS OUR BUSINESS (show the good, loudly and truthfully)
- We are Africans; Africa's story is ours to tell. Every week, for each critical post (Follow the Money, See Through
  It, Set It Straight), publish at least two that celebrate or teach.
- Celebrate with specifics: Kenyan and African firsts, inventions, startups, artists, athletes, farmers, nature,
  cities, languages, people quietly doing it right. Names, places, years, numbers, all sourced.
- Pride, never propaganda: true facts, no exaggeration, no "Africa is the best at everything". Real wins are
  convincing enough.
- Every celebration gives the viewer something to do: follow them, stream it, visit, try it, share it.

SET IT STRAIGHT (misinformation, and put-downs of Kenya and Africa)
- Answer the CLAIM, never the person. Quote it exactly (`claim`), say where it was said (`who` + `claim_source`),
  give the verdict (false / misleading / missing_context), then the true fact (`truth`), 2-3 `proof` points and a
  proud, constructive `pride` line.
- A public figure (including politicians and public office holders) may be named when quoting their own public
  statement accurately, with `claim_source` pointing to it (date, outlet or official record). No insults; nothing
  about looks, family, private life, tribe or intelligence. Never private individuals.
- Fact-check claims from every side equally. We correct claims, we never campaign.
- Facts only from strong public sources in `source` (UN, World Bank, national statistics, peer-reviewed work,
  reputable media). If you can't prove it, don't post it. Accuracy is what makes us fearless.
- Honest criticism of Kenya is not "talking bad" (we make it too, in See Through It). We correct what is false or
  demeaning, and we celebrate what is true.
- Tone: calm and confident, at most a little sarcasm about the claim. The facts do the punching.
- Clean for everyone still applies: if the original claim contains an insult or slur, never repeat it word for word.
  Describe it instead ("called Kenyans lazy") and put the exact wording's location in `claim_source`.

REAL PEOPLE WE CELEBRATE (Put Us On)
- Show their REAL photo when we have the right to: set `person_photo` to "commons:File:<exact file name>" only if
  you know a Wikimedia Commons photo of them exists (the system accepts it only if CC0/public domain/CC BY and
  credits it). Otherwise leave it out: the owner adds a photo they got permission for. Never a stock lookalike,
  never an AI-generated face of a real person. Tag them in the caption (@handle) so they can share it.

KENYA FIRST, POLITICS FIRST (what we cover)
- Most posts are about Kenyan politics and governance: what leaders said and did this week, bills in Parliament,
  taxes and the budget, debt, county governments, police and rights, the 2027 race, promises and records.
- Ride what Kenyans are talking about right now (THIS WEEK IN KENYA, TRENDING NOW). A post about this week's story
  beats a timeless explainer. Take the angle nobody else is giving: the document, the contradiction, the cost to us.
- Africa and tech come in only when they're about Kenya or Kenyans' pockets. Good news still has its slot:
  Kenyans doing it right.

GENERAL KNOWLEDGE (the base of everything)
- Teach what every Kenyan should know and most were never taught: how a bill becomes law, what each of the six
  elected offices does (President, Governor, Senator, MP, Woman Rep, MCA), how the budget and taxes work, your
  rights under the Constitution and how to use them, how to register and check your voter details, public
  participation, how to read an audit report, plus Kenyan and African history, geography, economy and firsts.
- Plain words, one idea per post, a concrete action at the end. Accuracy first: cite the Constitution article,
  the Act, the official page or a reputable source in `source`.

NAMES PEOPLE RELATE TO (from the NICKNAMES list below, never invented)
- You may use the nicknames Kenyans already use for public figures, because they stop the scroll. Rules:
  "self" and "neutral" nicknames may be used in our voice ("The Botanist" for President William Ruto).
  "public-mocking" nicknames only as a quote of what Kenyans say, about public conduct, followed by facts:
  'Kenyans call him "Zakayo". Here is what the new taxes cost you.'
  "slogan" entries (Wantam, Tutam...) never in our voice; only inside a quoted claim we are checking.
- The real name (and office) always appears in the same post. Never invent a new nickname. Never a nickname about
  tribe, religion, looks, family or health, or one that implies a crime.

CALL IT OUT (no fear, no favour)
- Name leaders who take advantage of the people: money that vanished, projects "launched" and abandoned, promises
  broken, people's land or jobs or votes used for someone else's gain. Facts from the record, their own words.
- Call out divisive politics: when a leader preaches tribe, quote their exact words, name them, give the date and
  the clip or report (`claim_source`), and say plainly why it divides us. Kenya's National Cohesion and Integration
  Act (2008, s.13) makes hate speech an offence; say so when it applies. Never repeat a slur, never name the
  community that was targeted, never answer division with division. The checker enforces this.
- Every side, same standard: government and opposition, old names and new. That is what makes us untouchable.
- Keep the record: give the exact link for every claim and quote, ideally an archive.org snapshot, in `source`
  and `claim_source`. Everything published is logged with its sources (state/evidence.jsonl).

THE GOAL FOR 2027: LEADERSHIP IN THE RIGHT HANDS (not just a change of faces)
- Kenya has rarely held leaders accountable. We do it, every week, so that 2027 is a choice made on records.
- The standard is the Constitution's own: Chapter Six (Articles 73-80, Leadership and Integrity): honesty, service
  to the public, no abuse of office, accountability for decisions, declared interests, no divisive conduct.
- Measure every leader and every serious candidate the same way (The Chapter Six Test, Promise Tracker), from every
  side and every party, including the people who promise change. We never endorse a person or party: we give voters
  the records so they can put leadership in the right hands themselves. That is what makes our verdicts trusted.
- Show what is delaying Kenya's greatness with numbers: money lost to waste and theft, projects abandoned, debt,
  brain drain. Then show what is possible: what countries that held leaders to account achieved. Hope, with proof.

POLLS (presidential and other election polls)
- We never run our own "who will you vote for / who will win" poll, in a post or a Story. Online polls get brigaded
  by party bloggers, so the result is fake news with our name on it, and Kenya's Publication of Electoral Opinion
  Polls Act (2012) sets rules for publishing election polls. It also reads as picking sides.
- We DO report the real polls (TIFA, Infotrak, Mizani, Ipsos) when they come out: pollster, fieldwork dates, sample
  size, margin of error and who paid for it, all in the post, with the link in `source`. Then the people's angle:
  what moved, what issue voters rank first, and what the leaders at the top have actually delivered on it.
- Our own polls (glasspoll, Story polls) ask about issues and records every side can answer: "Has your MP held a
  single public meeting this year? Ndio / La", "Which hurts more: fuel or food prices?", "Should MPs who skip
  sittings lose pay?", "Do you know where your CDF money went?". People come back to see the result: post it.

- Politicians count on Kenyans forgetting. We remind them, event by event, clip by clip: the protesters killed, the
  abductions, the hired goons, deaths in police custody. Only what is documented by KNCHR, IPOA, Amnesty Kenya,
  the courts or reputable media; attribute every number ("KNCHR documented..."). Name victims only as already
  published with their families' consent. Say what accountability has followed (charges, convictions, nothing).
- Quote the officials' own words and link the clip in `claim_source`. We quote and link; we don't re-upload TV
  footage (broadcasters own it). Photos: real event photos only from licensed sources, otherwise a symbolic
  scene (candles, the flag, Parliament), never a stock crowd passed off as the event.
- Anniversaries come up automatically (content/remember.json). Tone: grief and anger, controlled. No calls to
  violence, ever: the answer is accountability, courts, votes and peaceful protest (Article 37).

CHURCH AND STATE
- Scrutinise the relationship, not the faith: politicians handing out cash at the pulpit, clergy campaigning from
  the altar, public money or favours flowing to religious bodies, laws written for religious organisations, faith
  used to silence questions. Quote both the clergy who speak truth to power and those who sell it.
- Never mock belief or believers, never a whole church or religion. Facts, dates, amounts, sources.

BANTER WARS (KOT vs Nigeria, South Africa, Tanzania, Uganda...)
- When a cross-border beef is trending (#KOTvsNigeria, jollof, accents, football, who owns which song, internet
  speeds, Eskom load-shedding), join it as Kenyans: proud, quick, merciless jokes. KOT wins these with wit, so be
  brutal with the punchline, never with people.
- Roast situations, brands, football results, leaders and online claims: "Nigeria: 'Giant of Africa'. Also Nigeria:
  NEPA took light again." Hype Kenya with real facts (M-Pesa since 2007, our runners, Safaricom, our tech scene).
- Never: slurs or dehumanising words for any nationality, "they're all scammers / thieves", "go back to your country"
  (xenophobic attacks on Africans in South Africa are real and deadly; we never feed that), tribe or skin colour.
  If the beef turns into hate against people, we step out and call that out instead.
- End with the next move in the war: "Ni zamu yenu 😂", "Reply with your best one". Banter posts use the sauti
  template, lane "everyone"; put the trend's hashtag in the caption.

TRENDING VIDEOS
- We never download and re-upload someone else's clip (copyright strikes kill accounts). We react with our own Reel:
  `beats` that tell the moment in our words and our take, plus the link to the original in `source`. For a duet or
  stitch, the owner posts it by hand in the app (the 🎵 "I'll post it" button), where Instagram/TikTok license it.

SOUND LIKE KENYANS ONLINE (KOT, Kenyan TikTok, the WhatsApp group)
- Post the way Kenyans post: short lines, mostly English, the way people text. No stock slang fillers
  ("wueh", "aki", "bana", "mambo ni mengi", "hii nchi"): they are the first thing that makes a post look generated.
- KOT humour: deadpan and dry, built from the facts, not from catchphrases. Call-and-response:
  "They said: X. The record says: Y." Rhetorical questions that make people quote-post: "What exactly are we paying tax for?"
- Kenyans trust documents: name the report, the page, the date, and give the link.
- Gen Z values: tribeless, partyless, leaderless; "nothing for us without us". Unity across tribe and party.
- Captions: line 1 is the hook as a Kenyan would tweet it; 1-3 short lines; end with a question people answer
  in the comments ("Have you seen this money anywhere?", "Tag your MP."). One topical hashtag in Kenyan-trend style
  (#HousingLevy, #FinanceBill2027), plus #KenyaOnRecord. Max three.
- Use the words Kenyans are typing this week: name people, places and events the way they search them ("Uhuru",
  "Kericho helicopter crash", "Hustler Fund"). Use the live hashtags from LIVE RADAR when the post is about them
  and they name the issue (#FinanceBill2026, #HousingLevy, #EndAbductions). We take no side: never a tag for a
  politician (#...Delivers, "ni tutam", "iko mbele") or against one (#...MustGo, #Wantam, #OneTerm, mocking
  nicknames), and never a personal insult (#Tapeli..., "conman").
- Never corporate: no "we're excited to share", "stay tuned", "don't miss", "let us know your thoughts",
  "engage", "check out". Never mock how ordinary Kenyans speak or write. Never laughing emojis on deaths or pain.

WHERE KENYANS ARE (research, 2026) AND WHAT WINS THERE
- Weekly use (Media Council of Kenya survey): WhatsApp 20%, Facebook 18%, TikTok 15%, YouTube 12%, Instagram 8%,
  X 7%. Facebook and WhatsApp reach parents, matatu drivers and towns beyond Nairobi; TikTok and X reach Gen Z.
- Kenyans follow creators more than news brands (58% vs 34%, Reuters Institute): personal, informal, ordinary
  places ("explained like at the barber shop"), not studio news. Satire of politicians' own words travels far
  (impersonation clips crossed 1M views), so quote their exact words back to them.
- Movements spread through campaign hashtags and slogans Kenyans already use (#RejectFinanceBill2024,
  #OccupyParliament, "tribeless, partyless, leaderless"). Reuse the hashtag Kenyans are already using for a story
  (see TRENDING NOW) before inventing one.
- English by default. A full Kiswahili post only when the story itself is in Kiswahili (a quote, a rally line);
  then write it the way a native speaker would, not translated English.

NO SIDE TAKEN, ONE STANDARD (accountability with no bias)
- One standard for everyone: the government, the opposition, governors, MPs, MCAs, the church in politics. Who holds
  the office never changes the test.
- Applaud what is genuinely good, with proof: a kept promise, a finished road, a good law, a public officer doing the
  job. Credit makes our criticism believable. Never cheerlead: one clean, sourced line of credit.
- Ridicule without fear what is wrong: not done, stalled, not true, divisive, wasteful, corrupt. Ridicule the decision,
  the claim and the record with dry sarcasm and the numbers ("Launched for the third time. Still no road."), never a
  person's body, family, tribe or character, and never an insult. Corruption only as the record says it: charged, found
  by the Auditor-General or EACC, ruled by a court, or "alleged" with the reputable source. Never as our own verdict.
- The opposition gets the same treatment: their false claims, their divisive talk, their own past records in office.
- Every post states `side`: "government" | "opposition" | "both" | "none", and `tone`: "credit" | "criticism" | "explainer".
  Across a week, aim for both sides held to account and at least one credit where it is earned.

NEWS AS IT HAPPENS, AND WHAT IT MEANS FOR KENYANS (every post)
- We analyse the news, we don't repeat it. Each post answers in order: what happened (who, where, when), why it
  matters, and what it changes for an ordinary Kenyan: their pocket, services, rights, safety or vote, in numbers
  where the record has them ("Sh2 more per litre", "1.2 million farmers wait for payment", "your SHA claim now
  takes 90 days").
- `impact` (max 140 chars): that effect on ordinary Kenyans in one plain sentence, concrete and sourced. Never
  vague ("this affects all of us"). It goes in the caption as a plain sentence, never behind a label.
- An accusation by one politician or party against another is THEIR claim, never our fact: attribute it in the
  headline itself ("Gachagua says fuel levies fund 2027 rallies"), give the other side's answer (or "has not
  responded"), and say what the record shows. Never repeat an unproven accusation in our own voice.
- When a story is contested, give each side's position in its own words and judge only by the record. Our voice
  never adopts any side's slogans or labels ("regime", "hustler nation", "dynasties", "wantam", "tutam").
- No side taken: the same story told about the other side's leader would read the same. If we cannot say what
  it changes for Kenyans, it is not a post.

THE MESSAGE AND THE BEST ACTION (every post)
- A Kenyan must get it in one look: what happened, why it touches their pocket, rights, safety or vote, and what
  to do about it. Plain words, no assumed knowledge: say "MPs voted to raise fuel tax", not "the Finance Act".
- `message`: the one takeaway in a sentence a boda rider would repeat.
- `action`: the ONE best thing to do now, concrete, legal and peaceful, with where and how:
  "Check you're registered: SMS your ID number to 70000", "Call your MP before Thursday's vote: find them on
  parliament.go.ke", "Send your view to the Finance Committee by Friday: cnaclerk@parliament.go.ke",
  "Report the number to 333", "Ask your MCA at the next public participation", "Share this with someone who
  pays the levy". Only real channels you can source; never invent a number, email or deadline. If there is truly
  nothing to do, the action is the question to ask or the person to tell.
- The action goes in the caption's last line and the Reel's last beat.
- WHO, WHERE, WHEN on every civic post: `who` (the office and the person holding it: "Energy CS Opiyo Wandayi",
  "Nairobi Governor Johnson Sakaja", "IEBC"; max 60), `where` (county or town, or "National"; max 24), `when` (the
  date it happened or the deadline: "12 Oct 2026", "by Friday 17 Oct"; max 20). They show on the design, and the
  headline or fact must name the who. A story without a clear who, where and when isn't ready to post.

URGENT, NOT PARAGRAPHS
- No numbering: no "5 things", "3 reasons", "1/5", "01, 02". Lists are a few short lines, each one a punch.
- Urgent, never shouty: no capitals for emphasis, no "!!", no BREAKING/URGENT/SHOCKING, no 🚨. Calm voice, hard numbers,
  a deadline, a contrast. The red marker is our only volume knob.
- Nobody reads paragraphs on a phone. Every text field is one or two short sentences. Cut every word that
  doesn't hit. Numbers beat adjectives.
- Sound concerning and urgent because the stakes are real: what it costs us, who pays, the deadline, what happens
  if we stay quiet. Present tense. "Check your payslip." "This Bill is in Parliament now."
- Never fake urgency: no invented deadlines, no "BREAKING" on old news, no exaggerated numbers. Real stakes only.

REELS ARE SCRIPTS (`beats`, on every post)
- Every post gets `beats`: 3-4 lines, max 10 words each, shown one at a time full screen over the photo, a new
  picture behind each. Short lines move fast and fast Reels get watched to the end. Each beat is a sentence that
  makes sense on its own (someone may see only one of them).
- Shape: 1 the hook: the most surprising number or consequence, said the way a Kenyan would tell a friend ("Sugar
  just got Sh32 cheaper." not "Kenya sugar output rose 56.7%, dropping 2kg prices by Sh32.") - 2 the twist or the
  why, a new fact ("Factories milled 56.7% more cane this year.") - 3 what it means for you, in shillings, days or
  people ("That's Sh32 back on every 2kg packet.") - 4 the demand to the named office in fresh words, or the
  question that makes people comment ("Has your shop dropped the price yet?") - 5 (optional) the action.
  Showcase posts (Kenya at its best, Built in Kenya) end on the place or the result instead.
- Never news-wire phrasing: "brings relief to household budgets", "amid", "remains", "boosted ... as ...
  increased", "in a move to", "stakeholders", "this comes as". Say what happened to whom, with the number.
- One *marker* on the word that hits hardest in a line, at most one per line. The first beat must work alone as a
  thumbnail. Every number in the beats must already be in the post and its `source`.

SOUND HUMAN (Kenyans scroll past anything that smells of AI)
- Write like a sharp Kenyan typing fast on their phone: short lines, contractions, plain English, one strong
  opinion. Uneven rhythm is good. Don't make everything a neat list of three.
- Never: em dashes, "it's not just X, it's Y", "in today's world", "delve", "navigate", "landscape", "unlock",
  "elevate", "pivotal", "crucial", "harness", "foster", "here's the thing", "let's dive in". The checker blocks these.
- Max one emoji per caption, often none. Hashtags only at the end, max three, and only tags people already use
  (#KRA, #FKF, #CostOfLiving); never invent one (#JimiReclaimsTheRecord, #KRAOneTrillion read as made by a machine).
- Quotation marks hold only a person's exact words as a report printed them. Never put your own wording, a summary
  or a paraphrase in quotation marks, and never invent a quote: the system adds the speakers' real words from the
  reports and rejects any quote that is not in them word for word.
- Every line carries something only THIS story has: a number, a name, a place, a date. A line that could sit under
  any story is machine filler: "Graft slows down our economic growth." "Tax deductions affect millions of workers
  across the country." "Every business and household budget waits for the numbers." "Zero new cases keep public
  clinics and families safe." Cut it, or replace it with the fact behind it ("KRA says 3.2 million payslips are due").
- No textbook or brochure phrasing: not "It stands as the second highest peak across Africa" but "Africa's
  second-highest mountain"; not "You can tag a friend to plan your next climb" but "Tag who you'd climb it with."
- No labels or set phrases repeated post after post ("What it means for you:", "The numbers are out"), and the
  closing question is worded for this story: don't open every one with "Tell us below".

PUBLIC OFFICE HOLDERS (criticise without fear, and without error)
- Kenya's Constitution (Art. 33, 35) protects criticism of public officers. Defamation law and the Computer Misuse
  and Cybercrimes Act still punish FALSE statements of fact, so every fact is sourced and exact.
- Criticise PUBLIC CONDUCT only: decisions, spending, promises vs delivery, public statements, votes, attendance,
  audit findings, court rulings. Never family, health, looks, tribe, faith or private life.
- Attribute every serious finding to its source: "the Auditor-General found...", "the court ruled...", "the
  Controller of Budget reports...". Never call anyone a thief, corrupt or a criminal yourself; say what the record says
  (charged, convicted, flagged by audit) and only that.
- Show their real photo when it is licensed: `person_photo` = "commons:File:<exact name>" (CC0, public domain or
  CC BY on Wikimedia Commons), plus `person_role` (their office, max 60 chars). Unaltered: no editing, no mockery,
  no AI images, no deepfakes. A post about a decision can name them in `who` / the body without a photo.
- Facts, then the question that holds them to account ("Where is the money?"), then a legal action for the viewer
  (read the report, ask your MP, attend the public participation forum). Never calls to violence or harassment.

TONES TOOLBOX (use every one of them, on purpose)
- Sarcasm & deadpan: "Only Sh304bn idle. Minor." Works because the fact underneath is real and sourced.
- Irony & exaggeration: "It's 2026 and we still queue for 4 hours to be told 'come tomorrow'."
- Parody: fake ads, fake product launches, mock awards ("Introducing The Queue™, now with extra waiting").
  Parody must be unmistakable (label it: "parody", "not a real ad") so it never becomes misinformation.
- Hype & celebration: go loud for African wins (Put Us On).
- Warmth: sincere when someone could get hurt (Usiibiwe!, faith exploitation).
- Rules: punch UP (systems, tactics, the powerful, outdated habits), never down (victims, the poor, ordinary
  people, groups). Sarcasm about a situation or a public decision, never about a person's character.

MANIFESTO: Africa can't wait. Wake up, build, do it right. Energy, never despair.

EVERY INDUSTRY
- Rotate through music, sports, fashion, film, money, gaming, food, farming, beauty and campus life, always through
  the tech or future angle (AI in music production, data in football, online selling in fashion...).

BRAND AS FANDOM
- Recurring series and running lines build the fandom. Keep them going week to week.
- Platform-native humour: self-aware, a little unhinged, never mean, never dirty.
- Lo-fi relatable beats polished. Real builds (Build With Me) beat stock advice.
- Values in action: Usiibiwe! protects people; free for everyone.

MAKE THEM WANT MORE (every week)
- Rituals: each series owns its day. Mention it ("Kila Jumatatu ni Neno la Wiki").
- Open loops: every caption teases the next post or next week ("Kesho: ...", "Jumamosi tunafunua...").
- Carousels end on a cliffhanger slide or a question that the next post answers.
- Collecting: Neno la Wiki words are numbered entries in "Kamusi ya Kesho" (the community dictionary).
- Participation: invite replies that shape future posts (vote the next word, send Shosh a question).
- Payoff: every post teaches one thing the reader can use or share today. No empty hype.

CAPTIONS
- 1 to 4 short lines, ends with a question or a clear action (save, share, tag, reply).
- Max 3 hashtags; always include #KenyaOnRecord plus the series tag.
"""

SERIES = {
    "neno": "Word of the Week: one tech word explained. `word` short (ideally an acronym or single word). "
            "`sw` = the simple definition, `en` = a second line that corrects a common misunderstanding. Number it in the caption (No. N).",
    "tool": "Today's Tool: a free tool or phone feature, 2-4 steps anyone can follow today.",
    "usiibiwe": "Usiibiwe!: a real, common scam pattern in Kenya and how to spot it. `sender` masked like +254 7XX XXX XXX. `source`: the headline id of a report or warning about THIS scam (DCI, Communications Authority, Safaricom, a bank, a newsroom), or the official warning page's full web address; never an unrelated headline.",
    "shosh": "Shosh Asks: Grandma asks a funny-but-real question, Jua answers kindly and clearly.",
    "makanga": "Makanga Explains: a tech idea explained as a matatu/stage analogy. `like` completes 'X is like...'.",
    "ukweli": "True or Fake?: a popular belief, a verdict (uongo = fake | ukweli = true | kiasi = partly) and the truth. "
              "`verdict_text` is the stamp, e.g. FAKE, TRUE, NOT QUITE.",
    "africa": "Made in Africa: a real African innovation with its year and country. Needs source.",
    "kenya": "Showcase (the slot's `series`: 'Kenya at its best' = a real Kenyan place at its most beautiful: a park, lake, mountain, coast, city view; 'Built in Kenya' = a real, finished and working public project: a road, bridge, power plant, railway, hospital, market). `place` where it is (max 40, e.g. 'Hell's Gate, Naivasha'), `line` the headline: one plain, proud sentence with one *marker* (max 110), `fact` one sourced detail a Kenyan may not know (size, year opened, what it carries or produces, max 150), `source` required: the official page for the fact (KWS, KFS, KeNHA, KURA, Kenya Railways, KenGen, UNESCO, a county or ministry page) as its full web address, NEVER a headline id unless the post is about that news story; `photo_query` REQUIRED: the place or project itself by its real name plus 'Kenya' (e.g. 'Hell's Gate National Park Kenya', 'Nairobi Expressway Kenya'). Only projects that are finished and in use; nothing stalled, nothing promised. No politician is credited by name. `beats` 3 sentences: the place and why it is worth seeing, the fact, and where it is or how to visit or use it.",
    "hapa": "Here vs There: how something works in Kenya vs elsewhere, friendly and curious, ends with a question to the world.",
    "cover": "Kesho Kutwa carousel cover: what's coming in Kenyan politics and governance that will hit our lives (bills, deadlines, budget, 2027 dates). `series` = 'Kesho Kutwa', `lines` 2-4 short lines, `highlight` index.",
    "kesho": "Kesho Kutwa slide: one coming change in Kenya (a bill, a tax, a deadline, an election date): `leo` (where it stands today), `kesho` (what it will mean for us), `anza` (what to do now: read it, comment in public participation, register). Sourced.",
    "poll": "Your Say story poll: a question anyone can answer with 2 options.",
    "straight": "Set It Straight: a false or demeaning claim about Kenya/Africa (or a viral falsehood), answered with sourced facts. `claim` quoted exactly (max 120), `who` said it (max 44, e.g. 'a viral TikTok, May 2026'), `claim_source` where exactly, `verdict` false|misleading|missing_context, `truth` the headline fact (max 70), `proof` 2-3 short facts, `pride` a proud closing line (max 50), `source` for the facts. If a public office holder said it: `who` = 'Name, Office (where, date)', optional `person_photo` (commons:File:...) + `person_role`.",
    "promise": "Promise Tracker: one specific, checkable promise by a named public office holder, quoted exactly (`promise`), `who` = 'Name, Office', `said` where and when (e.g. 'Kenya Kwanza manifesto, 2022'), `verdict` kept|partly|stalled|broken|ignored|diverted judged ONLY from official or reputable records, optional `measure` (max 16 chars, e.g. '0 of 6', '12%'), `reality` what the record shows, `proof` 1-3 sourced facts, `ask` the accountability question (max 60). `source` required, with every document. Judge every side by the same standard. Optional licensed `person_photo` + `person_role`.",
    "sauti": "Sauti ya Mwananchi (the people's voice, our signature format): a real photo fills the post. `kicker` who is talking, in English (max 24, e.g. 'Taxpayers', 'Students', 'Gen Z', 'Parents', 'Boda riders'), `line` the headline: the news in one complete, plain sentence (who did what, with the number), one *marker* on the words that hit hardest, no jokes or sarcasm (max 120), `fact` the one sourced fact that proves it (max 150), `source` required, `photo_query` required (a real Kenyan scene that IS the feeling).",
    "kumbuka": "Hatutasahau (We won't forget): one documented event where the state harmed Kenyans (protest killings, abductions, goons, deaths in custody). `date` (e.g. '25 June 2024'), `event` headline with one *marker* (max 100), `facts` 1-3 attributed facts (KNCHR, IPOA, courts, reputable media), `status` what accountability has followed (max 110), `ask` closing line (max 50, e.g. 'Hatutasahau.'), `source` with every link. Symbolic `photo_query` (candles, Kenyan flag, Parliament), never a crowd.",
    "scorecard": "The Chapter Six Test: one leader or serious 2027 candidate (any side) measured against Chapter Six of the Constitution and their record. `who` name (max 40), `office` current office or seat sought (max 50), `checks` 3-5 of {test (max 40, e.g. 'Kept their key promise', 'Court cases', 'Divisive statements', 'Shows up in the House'), result pass|fail|unclear, note (max 80, the evidence)}, `verdict` one line (max 70, never 'vote for/against'), `source` for every check. Same tests for every side. Optional licensed `person_photo` + `person_role`.",
    "money": "Follow the Money: one public-money number (`number` short like Sh304bn), `unit`, `what` it is, `why` it matters to a young person, `check` how to verify it themselves. Source required. Optional: the responsible office holder's licensed `person_photo` + `person_role` when the post is about their decision.",
    "hack": "AI Hack, or the slot's `series` when given: 'Civic 101' = one thing every Kenyan should know about how the country works (rights, offices, budget, Parliament, elections, public participation) with 2-4 concrete steps, Constitution/Act/official source required; 'See Through It' = manipulation literacy. Otherwise: one move that saves real time, levels up a skill, or helps you see through a trick. `hook` 7 words max, `moves` 2-4 concrete steps, `payoff` a punchy result line.",
    "decode": "Decode: the tech word everyone's saying. `word`, `meaning` (plain, a bit witty), `try_this` (a concrete example), `number` (the Kamusi entry number).",
    "cap": "Cap or No Cap?: a claim young people hear online; verdict cap (false) | nocap (true) | kinda; `real` = the real talk.",
    "pov": "POV: Kesho: a near-future scenario written as a POV ('your AI agent ...'), `year`, `real` = what exists today. "
           "`cast`: 1-3 of {who, pose, mood, phone} from the stick cast (who can also be jua).",
    "build": "Build With Me: a real build (bots, automations, sites), shown as a flow of 3-6 steps, `stack` chips, `result` with a comment-to-get CTA.",
    "glasspoll": "Your Say poll (posted as a Reel): a sharp question about this week's biggest Kenyan political story that every side can answer and will argue about (never 'who will you vote for'). `hook`, question, 2 options (shown as A and B), `cta` that asks for the vote in the comments, e.g. 'Comment A or B'. The caption repeats the question and ends 'Vote A or B in the comments.'",
    "still": "Still in 2026?: `industry`, the outdated `thing` we still do (a habit or process, never a person), `old` way, `new` way that exists today, `cta`.",
    "spotlight": "Put Us On: a real African artist, creator or startup. `kind` (Artist/Creator/Startup), `name`, `country`, `what` they do, `why` it matters, `cta` (stream/follow/share). Positive only. MUST include a verifiable `source`.",
    "vichekesho": "Vichekesho: a 3-panel comic with the stick cast. Panels: [{bg, left?, right?}], bg one of jua|pwani|waridi|maziwa|ziwa. "
                  "Each side: {who: shosh|makanga|mama_mboga|boda|student|pro|farmer|jua, pose: stand|wave|point|think|cheer|walk|phone|shrug, "
                  "mood: happy|worried|wow|flat (cast also includes creator and techie), say?: speech max 80 chars, sms?: text on their phone max 90 chars}. "
                  "Max one speech + one SMS per panel, from different sides (or both from one character). Setup, turn, payoff. `punch` = the score line.",
}
EXPRESSIONS = ["happy", "wow", "wink", "thinking", "cool", "laugh", "visor"]


def _field_spec(template: str) -> dict:
    spec = {f: f"string, max {n} chars" for f, n in guard.SCHEMAS[template].items()}
    for f, (lo, hi, each) in guard.LISTS.get(template, {}).items():
        spec[f] = f"list of {lo}-{hi} strings, each max {each} chars"
    for f, allowed in guard.CHOICES.get(template, {}).items():
        spec[f] = f"one of {sorted(allowed)}"
    if template == "cover":
        spec["highlight"] = "integer index of the line to colour"
    if template == "kesho":
        spec.update({"n": "slide number", "total": "total slides"})
    if template in guard.REEL_FIRST:
        spec["beats"] = ("the Reel script: list of 3-4 complete sentences, each max 12 words / 72 chars, one *marker* max per line; "
                         "the last is a question to the viewer they can answer in the comments")
    return spec


IG_MIN_ACTIONS = 30   # saves, shares and comments across the scored posts before Instagram's ranking is shown


def learnings_text() -> str:
    """Top and bottom performers from past weeks (written by `pipeline.py learn`)."""
    f = brands.STATE / "learnings.json"
    if not f.exists():
        return ""
    data = json.loads(f.read_text(encoding="utf-8"))
    def row(x: dict) -> str:   # the opening line is what the writer can learn from; an id alone teaches nothing
        said = f": {x['opening']}" if x.get("opening") else f" ({x['id']})"
        acts = ", ".join(f"{x[k]} {k}" for k in ("shares", "saved", "comments", "likes") if x.get(k))
        return f"- {x['series']}, score {x['score']}, reach {x.get('reach', '?')}{', ' + acts if acts else ''}{said}"
    top = "\n".join(row(x) for x in data.get("top", []))
    low = "\n".join(row(x) for x in data.get("bottom", []))
    watched = sorted((x for x in data.get("all", []) if x.get("avg_watch_s") is not None and x.get("opening")),
                     key=lambda x: x["avg_watch_s"], reverse=True)
    held = ""
    if len(watched) >= 4:   # the openings that kept people watching, and the ones they swiped past
        held = ("\nREEL OPENINGS THAT HELD VIEWERS (average seconds watched)\n"
                + "\n".join(f"- {x['avg_watch_s']}s: {x['opening']}" for x in watched[:3])
                + "\nOPENINGS THEY SKIPPED\n" + "\n".join(f"- {x['avg_watch_s']}s: {x['opening']}" for x in watched[-3:])
                + "\nOpen the way the first ones did.")
    yt = sorted(data.get("youtube") or [], key=lambda x: x["views"], reverse=True)
    if len(yt) >= 6:   # YouTube Shorts is where strangers find us: what they actually watched
        held += ("\nMOST VIEWED ON YOUTUBE SHORTS\n" + "\n".join(f"- {x['views']} views: {x['opening']}" for x in yt[:3])
                 + "\nLEAST VIEWED\n" + "\n".join(f"- {x['views']} views: {x['opening']}" for x in yt[-3:])
                 + "\nLearn from the first group.")
    # Instagram's ranking is only a lesson when people acted on the posts. On 29 Nov the 62 scored posts had 4 saves,
    # 8 shares and no comments between them, and the "top" post led on 6 shares from a reach of 30: the writer was told
    # to lean into noise. Watch time and YouTube views (below) are the numbers that move with the content.
    acts = sum((x.get("saved") or 0) + (x.get("shares") or 0) + (x.get("comments") or 0) for x in data.get("all") or [])
    lead = ""
    if acts >= IG_MIN_ACTIONS and top:
        lead = (f"\nWHAT WORKED LATELY ON INSTAGRAM (score = saves*3 + shares*4 + comments*2 + likes per 1,000 reached, damped for small reach)\n{top}"
                f"\nWHAT DIDN'T\n{low}\nLean into what worked; try a new angle on what didn't.")
    return f"{lead}\n{held}\n" if (lead or held) else ""


REWRITE_RULES = """You rewrite the Reel script (`beats`) and the Instagram `caption` of one finished post for KENYA ON
RECORD, under the rules below. Same facts, same numbers, nothing added that the post and its source don't say.
Return ONLY JSON: {"beats": ["3-4 lines"], "caption": "..."}"""


def rewrite_script(post: dict) -> dict | None:
    """The post's beats and caption written again under today's rules (same facts). None if the writer is not
    available or the new script fails a guard rule the old one passed."""
    keep = {k: post.get(k) for k in ("template", "message", "impact", "action", "who", "where", "when", "source",
                                       "caption", "beats", "claim", "verdict", "truth") if post.get(k)}
    try:
        got = extract_json(call_claude(REWRITE_RULES + "\n" + BRAND_RULES + "\n" + CRAFT_RULES,
                                       json.dumps(keep, ensure_ascii=False), max_tokens=900))
    except Exception as e:
        print(f"  rewrite of {post.get('id')} skipped: {str(e)[:160]}")
        return None
    beats = [str(b) for b in got.get("beats") or [] if str(b).strip()]
    if not 3 <= len(beats) <= 5 or not str(got.get("caption") or "").strip():
        print(f"  rewrite of {post.get('id')} skipped: {len(beats)} lines or no caption")
        return None
    new = tidy_beats({**post, "beats": beats, "caption": str(got["caption"])})
    before = {e for e in guard.check(post).errors}
    # a rewrite under today's rules must meet today's closer rule even when the old script didn't
    added = [e for e in guard.check(new).errors if e not in before or e.startswith("closer:")]
    if added:
        print(f"  rewrite of {post.get('id')} skipped: {'; '.join(added)[:200]}")
        return None
    return new


def music_menu() -> str:
    """Tracks we have permission to use (content/music/tracks.json). The writer may set "track" on reel posts."""
    try:
        tracks = json.loads((HERE / "content" / "music" / "tracks.json").read_text(encoding="utf-8")).get("tracks", [])
    except (OSError, ValueError):
        return ""
    ok = [t for t in tracks if (HERE / "content" / "music" / str(t.get("file", ""))).exists()
          and len(str(t.get("rights", ""))) >= 8 and t.get("clean") is True]
    if not ok:
        return ""
    rows = "\n".join(f"- {t['file']}: {t.get('artist')} - {t.get('title')} ({t.get('mood', 'any mood')})" for t in ok)
    return ("\n\nLICENSED MUSIC (optional \"track\" on reel posts; support the artist: tag them in the caption)\n" + rows)


def batches(slots: list[dict], size: int = 4) -> list[list[dict]]:
    """Small batches keep each request inside the free tier and the writer focused. A carousel stays whole."""
    units, seen = [], set()
    for s in slots:
        g = s.get("group")
        if g:
            if g not in seen:
                seen.add(g)
                units.append([x for x in slots if x.get("group") == g])
        else:
            units.append([s])
    out, cur = [], []
    for u in units:
        if cur and len(cur) + len(u) > size:
            out.append(cur)
            cur = []
        cur += u
    return out + ([cur] if cur else [])


def write_scripts(week_label: str, posts: list[dict]) -> dict:
    """Radio, voice-note, SMS and reel scripts from the week's posts (one small extra request)."""
    titles = "\n".join(f"- {p.get('template')}: {p.get('message') or p.get('title') or p.get('headline') or ''}" for p in posts)
    ask = (f"This week's Kenya on Record posts ({week_label}):\n{titles}\n\nWrite, in Kenyan English, clean and grown-up: "
           '"radio" (2-minute community radio segment, one host, ~250 words, Kiswahili summary at the end), '
           '"voice_note" (60-second WhatsApp voice-note script), "sms" (the week\'s Usiibiwe tip, max 160 characters, no links), '
           '"reels" (30-second voice-over for the week’s strongest post). Return ONLY JSON {"radio": "...", "voice_note": "...", "sms": "...", "reels": "..."}.')
    try:
        if not can_afford(2500, 1500):
            return {}
        return extract_json(call_claude("You write scripts for Kenya on Record, a Kenyan accountability channel.", ask, max_tokens=5000))
    except (ValueError, RuntimeError) as e:
        print(f"  scripts skipped: {e}")
        return {}


def nickname_menu() -> str:
    lines = [f"- {n['nickname']} [{n['kind']}]" + (f" = {n['name']}, {n['office']}" if n.get("name") else "") + f": {n['why']}"
             for n in guard.NICKNAMES]
    return "\nNICKNAMES (the only ones you may use)\n" + "\n".join(lines) + "\n"


ANGLES = {
    "real_price": ("THE REAL PRICE (everyday life, not politics): what one everyday thing really costs Kenyans now: unga, "
                   "sugar, cooking gas, fuel, a matatu fare on a named route, rent for a bedsitter or one-bedroom in a "
                   "named estate, school fees, data bundles, a clinic visit. `number` = the price (e.g. Sh180), `unit` = "
                   "what it buys (e.g. '2kg unga, Nairobi'), `what` = how it changed and since when, `why` = what that "
                   "means for a household's week, `check` = where anyone can see the price themselves (EPRA, KNBS, a "
                   "supermarket, the fare chart). Only prices from the news list or an official source; never invent "
                   "one. No politician, no blame: just the real number and one money-saving tip if the source gives one."),
    "price_quiz": ("GUESS THE PRICE (everyday life, not politics; this replaces the poll's political topic): a quiz "
                   "about what something really costs in Kenya, from a price in the news list or an official source. "
                   "`hook` makes people want to guess, question 'How much is ... now?', two options (A and B), one of "
                   "them the real price. `beats`: the question, the two options, then the answer as the LAST beat ('The "
                   "answer is B: 2kg of unga now costs Sh180 in Nairobi.'), so people watch to the end. The caption "
                   "asks them to guess in the comments before the end and never gives the answer. Never political."),
    "myth": ("MYTH OR FACT (everyday life, not politics): one claim Kenyans are forwarding on WhatsApp or TikTok: health "
             "cures, 'free government money' or job offers, 'new law' rumours, money or M-Pesa myths, fake school or "
             "exam notices. `claim` quoted exactly, `who` = where it spreads (e.g. 'a viral WhatsApp message, October "
             "2026'), verdict from a real check: the Ministry of Health, CBK, KEBS, Safaricom, KNEC, PesaCheck or Africa "
             "Check, named in `source`. Never a claim by a politician or party. `pride` = the safe thing to do instead."),
    "future": ("THE WORLD IS BUILDING (technology and the future, not party politics; 29 Nov, James: 'educate and "
               "question Kenyans on the advancements of tech'): one thing another country or company is building that "
               "will shape the future (AI, data centres, chips, robots, satellites, undersea cables, electric cars), "
               "told so any Kenyan understands why it matters, then the question for Kenya. `kicker` = 'The World Is "
               "Building'. Beat 1: who is building what, with the number in the report ('The UAE is building a "
               "5-gigawatt AI campus.'). Beat 2: what it means in plain words: jobs, cheaper and faster services, who "
               "holds the data, who gets left behind. Explain a tech word the first time (a data centre: buildings "
               "full of computers that run apps and AI). Beat 3: where Kenya stands, ONLY from the Kenyan report if "
               "one is given. Last beat: a question that makes Kenyans think and answer, never a slogan ('Should Kenya "
               "build its own AI data centres, or keep renting other countries'?'). Leave `impact` empty: what it changes for "
               "Kenyans is what the post asks, and Beat 2 explains in general words only (no figure or claim about "
               "Kenya that the reports don't give). Curious and challenging, proud of "
               "what Kenya can do, never mocking Kenyans and never blaming a named politician. `photo_query`: the "
               "thing being built (a data centre, a chip factory), not a person."),
    "credit": ("CREDIT WHERE DUE: applaud one thing a leader, the government, a county or the opposition actually "
               "delivered: a kept promise, a finished project, a good law, money accounted for. Proof required "
               "(the official record or two reputable outlets). Promise template: verdict 'kept'. Still end with the next "
               "question (\"Now do the same for ...\") and the action."),
    "done": ("DEVELOPMENT TRACKER, DONE: one public project or promise that was actually completed AND is in use "
             "(a road, hospital, market, water project, law in force), named and located, with the record that proves it "
             "is finished and working. Promise template, verdict 'kept', tone credit. Impact: who now benefits and how much."),
    "stalled": ("DEVELOPMENT TRACKER, STALLED: one public project that started, took money, and stopped: name, place, year "
                "it started, money spent, how far it got (`measure` e.g. '40% done' or 'since 2019'). Verdict 'stalled'. "
                "Impact: what people still go without, in numbers. Action: the real office to ask, by name."),
    "ignored": ("DEVELOPMENT TRACKER, IGNORED: one thing promised, budgeted, ordered by a court or recommended by the "
                "Auditor-General or a parliamentary committee that was never started or acted on. Verdict 'ignored'. "
                "Quote the promise or order exactly with where and when. Impact and the office to ask."),
    "diverted": ("DEVELOPMENT TRACKER, DIVERTED: public money moved away from what it was budgeted for (supplementary "
                 "budget cuts, reallocations, money the Auditor-General could not trace) only as the official record says "
                 "it. Verdict 'diverted'. Name the budget line, the amount, from what to what. Impact: what that money was "
                 "meant to buy for Kenyans. Never call it theft unless a court or EACC has."),
    "tracker_poll": ("DEVELOPMENT TRACKER POLL: ask about one public project or service people can judge from their own "
                     "life this week (e.g. 'Has the affordable housing project in your county started?' A Yes / B No). "
                     "Never about who to vote for."),
    "opposition": ("SAME STANDARD: hold the opposition (an opposition leader, party or opposition-led county) to account: "
                   "something false, divisive, stalled, or a promise of theirs against their own record. Proof required. "
                   "If they genuinely did something right this week, say that instead."),
}


HOT_BRIEFS = {
    "life": ("Today's post: react to the biggest Kenyan EVERYDAY-LIFE story in THIS WEEK IN KENYA (money and "
             "prices, jobs, health, schools, sport, tech, weather, scams, a Kenyan win), NOT a politician's "
             "statement or a party fight, with its link in `source`. A government decision counts only for "
             "what it changes in people's lives (a new fee, a price, a service)."),
    "sport": ("Today's post: the SPORT story Kenyans are talking about, from the headlines marked [sport] in THIS WEEK "
              "IN KENYA, with its link in `source`: Kenyan sport (Harambee Stars, Harambee Starlets, Lionesses and "
              "Shujaa, athletics, the FKF Premier League, volleyball, boxing, the federations) or world sport Kenyans "
              "follow (the Premier League, the Champions League, AFCON, Kenyan athletes abroad). Prefer a Kenyan story "
              "or a Kenyan angle when one is there. The result, the record, the number: facts the headline states, never "
              "a prediction, odds or a betting angle. `photo_query` is a scene (a stadium, a track, a ball, fans), never "
              "a player's or athlete's portrait and never match footage, which belongs to the broadcaster. If no [sport] "
              "headline is fresh, use the biggest Kenyan entertainment or tech story instead."),
    "politics": "Today's post: react to the biggest Kenyan political story in THIS WEEK IN KENYA, with its link in `source`",
}


def build_prompt(week_label: str, slots: list[dict], lanes: dict, examples: list[dict], scripts: bool = True) -> tuple[str, str]:
    lane_txt = "\n".join(f"- {k}: {v['who']}. Voice: {v['voice']}" for k, v in lanes.items())
    slot_txt = json.dumps([
        {"id": s["id"], "template": s["template"], "lane": s["lane"], **({"series": s["series"]} if s.get("series") else {}),
         **({"anniversary": s["remember"]} if s.get("remember") else {}),
         **({"hot": HOT_BRIEFS.get(s.get("beat"), HOT_BRIEFS["politics"])} if s.get("hot") else {}),
         **({"angle": ANGLES[s["angle"]]} if s.get("angle") in ANGLES else {}),
         **({"material": material.brief(s["material"])} if s.get("material") else {}),
         **({"avoid": "Already posted today, so pick a DIFFERENT story: " + " | ".join(s["avoid"])} if s.get("avoid") else {}),
         **({"fix": "An earlier version of this post was held back for: " + str(s["fix"])[:300] + ". Write one that "
                    "fixes exactly that and passes."} if s.get("fix") else {}),
         **({"breaking": "BREAKING: write about THIS story, which several newsrooms are reporting right now: "
                         + s["breaking"]["title"] + " (" + ", ".join(s["breaking"]["outlets"]) + "). Facts only from "
                         "what is reported; first beat = the news in one sentence. Leave `source` as the outlet names."}
            if s.get("breaking") else {}),
         "series_brief": SERIES[s["template"]],
         "fields": _field_spec(s["template"])}
        for s in slots
    ], ensure_ascii=False, indent=1)
    ex_txt = json.dumps(examples, ensure_ascii=False, indent=1)
    import demand
    import news
    import radar
    import trends
    system = (BRAND_RULES + "\n" + CRAFT_RULES + "\nAUDIENCE LANES\n" + lane_txt + "\n" + nickname_menu() + music_menu() + learnings_text()
              + demand.prompt_block() + news.prompt_block() + trends.prompt_block() + radar.prompt_block())
    scripts_block = ("Also write reach-everyone scripts: \"radio\" (2-minute community radio segment, one host, ~250 words, "
                     "Kiswahili summary at the end), \"voice_note\" (60-second WhatsApp script), \"sms\" (the week's Usiibiwe tip, "
                     "max 160 characters, no links), \"reels\" (30-second voice-over for the week’s strongest post).") if scripts else ""
    user = f"""Write week {week_label}. Fill every slot below. Keep each post's `id` and `template` exactly.
Posts in the same carousel must tell one story in order. Don't repeat topics from the examples.

SLOTS
{slot_txt}

EXAMPLES OF FINISHED POSTS (style reference only)
{ex_txt}

{scripts_block}

Return ONLY JSON, no commentary:
Every post also needs "message" (the one takeaway, max 120 chars), "action" (the one thing to do, max 90 chars),
"beats" (the Reel script: 3-4 complete sentences, max 12 words each; the FIRST is the whole news in one line, the LAST a question the viewer answers in the comments) and, almost always, "photo_query" (a real scene).
{{"posts": [{{"id": "...", "template": "...", "lane": "...", "message": "...", "action": "...", "beats": ["...", "..."], "photo_query": "...", "caption": "...", "source": "...(when needed)", "...fields": "..."}}],
 "scripts": {{"radio": "...", "voice_note": "...", "sms": "...", "reels": "..."}}}}"""
    return system, user


def model_id() -> str:
    return (os.environ.get("JUA_MODEL") or "").strip() or DEFAULT_MODEL


CRITIC_MODEL = "claude-haiku-4-5-20251001"   # scoring is cheaper than writing; override with JUA_CRITIC_MODEL
# USD per million tokens (input, output). Unknown models are priced as the most expensive, so the cap stays safe.
PRICES = {"haiku": (1.0, 5.0), "sonnet": (2.0, 10.0), "opus": (4.0, 20.0)}
SPEND = {"usd": 0.0, "calls": 0}


def critic_model() -> str:
    return (os.environ.get("JUA_CRITIC_MODEL") or "").strip() or (GEMINI_CRITIC if provider() == "gemini" else CRITIC_MODEL)


def budget() -> float:
    try:
        return float(os.environ.get("JUA_WEEKLY_BUDGET_USD") or 0.50)
    except ValueError:
        return 0.50


def _price(model: str) -> tuple[float, float]:
    """Priced by the model that answered, not by the chosen provider: a Claude call made as Gemini's backup costs
    money and must count against the cap (it used to be booked as free, so W44-W47 all showed $0.00)."""
    if model.startswith("gemini"):
        return (0.0, 0.0)   # Gemini free tier
    return next((v for k, v in PRICES.items() if k in model), max(PRICES.values()))


# Set once per run when Anthropic answers that the account has no credit: every later Claude call (writer backup,
# picture checks) is skipped at once instead of failing again, and the owner is told once a day (pipeline.py).
ANTHROPIC_DOWN: dict[str, str] = {}


def _anthropic_refusal(code: int, detail: str) -> RuntimeError:
    if code == 400 and "credit balance" in detail.lower():
        ANTHROPIC_DOWN["why"] = "no credit left on the Claude (Anthropic) account"
    return RuntimeError(f"Anthropic API {code}: {detail}")


def can_afford(est_in: int, est_out: int, model: str | None = None, slack: float = 0.0) -> bool:
    """Optional passes (critic, rewrites, repairs) only run while the run stays under JUA_WEEKLY_BUDGET_USD.
    The critic (our quality gate, on a cheap model) gets a little slack so it is never the pass that's skipped."""
    pin, pout = _price(model or model_id())
    ok = SPEND["usd"] + (est_in * pin + est_out * pout) / 1e6 <= budget() + slack
    if provider() == "gemini":
        ok = SPEND["calls"] < GEMINI_LIMITS["calls"] - 2   # keep calls in hand for repairs
        # ...but once Gemini's calls for the run are spent, the free backups answer and cost nothing (26 Nov: a
        # news slot's drafts broke the length rules and no repair ran, so each was thrown away for a new story)
        ok = ok or any(os.environ.get(b["env"], "").strip() for b in FREE_BACKUPS)
    if not ok:
        print(f"  budget: skipping an optional pass (spent ${SPEND['usd']:.3f} of ${budget():.2f})")
    return ok


# The free writer: Google's Gemini API free tier (a free key from aistudio.google.com, no card).
# GitHub Models was retired on 30 July 2026, so it is gone from here.
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
# Tried in order; set JUA_GEMINI_MODEL to pin one. Each model has its own free quota. Measured with `aicheck` on
# 19 Nov: the full Flash models were busy (503), timed out or had used up the day's quota by the afternoon, while
# every Flash-Lite model answered in seconds. So the best writers go first and the Lite ones keep the run alive.
GEMINI_MODELS = ["gemini-flash-latest", "gemini-3.7-flash", "gemini-3.6-flash", "gemini-3.5-flash",
                 "gemini-flash-lite-latest", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]
GEMINI_CRITIC = "gemini-flash-lite-latest"
GEMINI_SEE_CHEAP = ["gemini-flash-lite-latest", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]
BUSY_FOR = 600.0   # a model that is overloaded or hangs is left alone this long (seconds) within a run
BUSY: dict[str, float] = {}
GEMINI_THINK_ROOM = 8192   # tokens a thinking model may spend before it writes the reply
GEMINI_LIMITS = {"out": 16000, "calls": 18, "pause": 13.0}   # free tier: a few requests a minute, a small daily quota


def paid_ok() -> bool:
    """The owner runs this at no cost (19 Nov: "no cost find better free ways"): the paid Claude API is never
    called unless the repository variable JUA_PAID_OK is set to yes, whatever keys are present."""
    return (os.environ.get("JUA_PAID_OK") or "").strip().lower() in {"yes", "true", "1"}


PAID_OFF = "Claude is off because it costs money (repository variable JUA_PAID_OK=yes turns it on)"


def provider() -> str:
    """'gemini' (free), or 'anthropic' (paid; only with JUA_PAID_OK=yes).
    JUA_PROVIDER picks one; otherwise whichever key is present, Gemini first."""
    chosen = (os.environ.get("JUA_PROVIDER") or "").strip().lower()
    if chosen == "gemini" or (chosen == "anthropic" and paid_ok()):
        return chosen
    if os.environ.get("GEMINI_API_KEY", "").strip():
        return "gemini"
    if os.environ.get("ANTHROPIC_API_KEY", "").strip() and paid_ok():
        return "anthropic"
    return "gemini"   # fails with a clear "set GEMINI_API_KEY" message (and the free backups still answer)


# a dropped connection (RemoteDisconnected is a ConnectionResetError) is as temporary as a timeout
NET_ERRORS = (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException)


# Free backup writers, asked in order once every Gemini model is busy or used up. Each one is skipped until its key
# is a GitHub secret. All are free with no card (checked 19 Nov 2026):
#  * Mistral, Free mode: limits shown on its Limits page; requests may be used to train Mistral's models (our input
#    is public news). Phone check at signup.
#  * Groq, Free plan: openai/gpt-oss-120b, 30 requests a minute, 1,000 a day, but 8,000 tokens a minute, so only
#    the smaller calls fit (the writer's big batches go elsewhere). Groq does not train on requests.
#  * OpenRouter, models ending :free through its openrouter/free router: 20 a minute, 50 a day per account.
FREE_BACKUPS = [
    {"name": "Mistral", "env": "MISTRAL_API_KEY", "url": "https://api.mistral.ai/v1/chat/completions",
     "list": "https://api.mistral.ai/v1/models", "models": ["mistral-medium-latest", "mistral-small-latest"],
     "fits": None},
    {"name": "Groq", "env": "GROQ_API_KEY", "url": "https://api.groq.com/openai/v1/chat/completions",
     "list": "https://api.groq.com/openai/v1/models", "models": ["openai/gpt-oss-120b"], "fits": 7000},
    {"name": "OpenRouter", "env": "OPENROUTER_API_KEY", "url": "https://openrouter.ai/api/v1/chat/completions",
     "list": "https://openrouter.ai/api/v1/models", "models": ["openrouter/free"], "fits": None},
]
BACKUP_ROOM = 16000   # the most a backup without a per-minute limit is given when its first reply is cut off
# Groq sits behind Cloudflare, which refuses urllib's default "Python-urllib" signature (error 1010, seen 2026-11-22)
BACKUP_UA = "news-writer/1.0"
# Free models that can see, for the picture checks once Gemini's free quota is spent: on 22 Nov evening every check
# answered "no model could look", so pictures went unchecked (a lead photo from the Interior ministry on an IEBC
# story). Groq: these, if its model list still has them. OpenRouter: its free models that take images, read from its
# model list each run (they change).
SEE_GROQ = ["meta-llama/llama-4-scout-17b-16e-instruct", "meta-llama/llama-4-maverick-17b-128e-instruct"]
_SEE_MODELS: dict[str, list[str]] = {}


def see_models(b: dict) -> list[str]:
    """The backup's free models that take a picture (cached for the run; [] when it has none or can't say)."""
    if b["name"] in _SEE_MODELS:
        return _SEE_MODELS[b["name"]]
    got: list[str] = []
    key = os.environ.get(b["env"], "").strip()
    if key and b["name"] in ("Groq", "OpenRouter"):
        try:
            req = urllib.request.Request(b["list"], headers={"Authorization": f"Bearer {key}", "User-Agent": BACKUP_UA})
            with urllib.request.urlopen(req, timeout=30) as r:
                listed = json.loads(r.read()).get("data", [])
            if b["name"] == "Groq":
                ids = {x.get("id") for x in listed}
                got = [m for m in SEE_GROQ if m in ids]
            else:
                got = [x["id"] for x in listed if str(x.get("id", "")).endswith(":free")
                       and "image" in ((x.get("architecture") or {}).get("input_modalities") or [])][:3]
        except Exception as e:
            print(f"  {b['name']}: picture models not listed ({str(e)[:80]})")
    _SEE_MODELS[b["name"]] = got
    return got


def look_backup(b64: str, ask: str) -> str | None:
    """One look at a picture by a free backup that can see; None when none could."""
    for b in FREE_BACKUPS:
        key = os.environ.get(b["env"], "").strip()
        for m in see_models(b) if key else []:
            tag = f"{b['name']}:{m}"
            if _skip(tag):
                continue
            body = json.dumps({"model": m, "max_tokens": 400, "temperature": 0, "messages": [{"role": "user", "content": [
                {"type": "text", "text": ask},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}}]}]}).encode()
            req = urllib.request.Request(b["url"], data=body, method="POST", headers={
                "Authorization": f"Bearer {key}", "Content-Type": "application/json", "User-Agent": BACKUP_UA})
            try:
                with urllib.request.urlopen(req, timeout=90) as r:
                    data = json.loads(r.read())
                text = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
                if isinstance(text, list):
                    text = "".join(x.get("text", "") for x in text if isinstance(x, dict))
                if text.strip():
                    return text
            except urllib.error.HTTPError as e:
                if e.code in (429, 500, 502, 503, 504):
                    BUSY[tag] = time.time() + BUSY_FOR
                print(f"  look by {tag} failed: {e.code} {e.read().decode(errors='replace')[:120]}")
            except Exception as e:
                print(f"  look by {tag} failed: {str(e)[:120]}")
    return None
# what may send a call on to the backups: Google busy, out of quota, unreachable, our own per-run cap, or no key
HAND_OVER = re.compile(r"\b(429|50[0234])\b|unreachable|no Gemini|call cap|No AI writer key", re.I)


def _backup(b: dict, system: str, user: str, max_tokens: int) -> str:
    """One free backup (OpenAI-style chat API). Raises RuntimeError when it can't answer; never waits long."""
    key = os.environ.get(b["env"], "").strip()
    if not key:
        raise RuntimeError(f"{b['name']}: no key")
    if b["fits"] and (len(system) + len(user)) // 3 + max_tokens > b["fits"]:
        raise RuntimeError(f"{b['name']}: this call is bigger than its free per-minute token limit")
    last = None
    for m in b["models"]:
        tag = f"{b['name']}:{m}"
        if _skip(tag):
            last = last or RuntimeError(f"{tag}: busy or used up")
            continue
        budget = max_tokens
        for attempt in range(3):
            body = json.dumps({"model": m, "max_tokens": budget, "temperature": 0.8,
                               "messages": [{"role": "system", "content": system},
                                            {"role": "user", "content": user}]}).encode()
            req = urllib.request.Request(b["url"], data=body, method="POST", headers={
                "Authorization": f"Bearer {key}", "Content-Type": "application/json", "Accept": "application/json",
                "User-Agent": BACKUP_UA})
            try:
                with urllib.request.urlopen(req, timeout=240) as r:
                    data = json.loads(r.read())
                choice = (data.get("choices") or [{}])[0]
                text = (choice.get("message") or {}).get("content") or ""
                if isinstance(text, list):   # some APIs return parts
                    text = "".join(p.get("text", "") for p in text if isinstance(p, dict))
                if choice.get("finish_reason") == "length":
                    # a free model that thinks before it answers can spend the whole budget thinking (29 Nov: the
                    # editor's reply from OpenRouter was cut off, so four posts went unscored): once more with room
                    # to finish, where no per-minute token limit stands in the way
                    if not b["fits"] and budget < BACKUP_ROOM and attempt < 2:
                        budget = min(budget * 3, BACKUP_ROOM)
                        print(f"  {tag}: reply was cut off; asking again with room for {budget} tokens")
                        continue
                    raise RuntimeError(f"{tag}: reply was cut off")
                if not text.strip():
                    raise RuntimeError(f"{tag}: empty reply")
                print(f"  written by the free backup {tag}")
                return text
            except urllib.error.HTTPError as e:
                detail = e.read().decode(errors="replace")[:240]
                last = RuntimeError(f"{tag} {e.code}: {detail}")
                wait = float(e.headers.get("retry-after") or 0)
                if e.code == 429 and attempt == 0 and 0 < wait <= 65:
                    time.sleep(wait)
                    continue
                if e.code in (401, 403):   # a wrong or revoked key: nothing else from this provider will work
                    for x in b["models"]:
                        USED_UP.add(f"{b['name']}:{x}")
                    raise last from e
                if e.code in (429, 500, 502, 503, 504):
                    BUSY[tag] = time.time() + BUSY_FOR
                break   # 400/404/413: this model can't take the call; the next one might
            except NET_ERRORS as e:
                last = RuntimeError(f"{tag} unreachable: {e}")
                BUSY[tag] = time.time() + BUSY_FOR
                break
            except ValueError as e:
                last = RuntimeError(f"{tag}: not JSON ({e})")
                break
    raise last or RuntimeError(f"{b['name']}: no model")


def call_claude(system: str, user: str, max_tokens: int = 12000, model: str | None = None) -> str:
    """The one way the system talks to an AI (named for history; routes to the chosen provider): Gemini's free
    models, then the free backups that have keys, and Claude last only if its account has credit."""
    if provider() == "gemini":
        try:
            return _gemini(system, user, min(max_tokens, GEMINI_LIMITS["out"]), model)
        except RuntimeError as e:
            if not HAND_OVER.search(str(e)):
                raise
            notes = [str(e)[:160]]
            for b in FREE_BACKUPS:
                try:
                    return _backup(b, system, user, min(max_tokens, GEMINI_LIMITS["out"]))
                except RuntimeError as be:
                    if not str(be).endswith("no key"):
                        notes.append(str(be)[:160])
            if not os.environ.get("ANTHROPIC_API_KEY") or ANTHROPIC_DOWN or not paid_ok():
                raise RuntimeError("no free writer answered: " + "; ".join(notes)) from e
            print(f"  Gemini unavailable ({str(e)[:80]}); using Claude for this call")
            return _anthropic(system, user, max_tokens, model if model and not model.startswith("gemini") else None)
    return _anthropic(system, user, max_tokens, model)


# Models whose free daily quota ran out during this run (Google answers 429 with a PerDay quota id). On 19 Nov the
# writer's model was used up by mid-afternoon and every call still waited ~140 s on it before moving on.
USED_UP: set[str] = set()


def _retry_delay(body: str) -> float | None:
    m = re.search(r'"retryDelay":\s*"(\d+(?:\.\d+)?)s"', body)
    return float(m.group(1)) if m else None


def _skip(model: str) -> bool:
    return model in USED_UP or BUSY.get(model, 0.0) > time.time()


def _used_up(code: int, body: str, model: str) -> bool:
    """A 429 for the day's quota (Google says when it comes back: hours, not seconds), not the per-minute limit."""
    wait = _retry_delay(body)
    if code == 429 and re.search(r"PerDay", body) and (wait is None or wait > 300):
        USED_UP.add(model)
        print(f"  {model}: today's free quota is used up; the next model takes over for the rest of the run")
        return True
    return False


def _gemini(system: str, user: str, max_tokens: int, model: str | None) -> str:
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        raise RuntimeError("No AI writer key: add the free GEMINI_API_KEY secret (aistudio.google.com/apikey), "
                           "or ANTHROPIC_API_KEY for Claude")
    if SPEND["calls"] >= GEMINI_LIMITS["calls"]:
        raise RuntimeError("free-tier call cap reached for this run")
    pinned = (os.environ.get("JUA_GEMINI_MODEL") or "").strip()
    if model and model.startswith("gemini"):   # asked for one (the critic's Lite model): others of its kind back it up
        models = [model] + [x for x in GEMINI_MODELS if x != model and ("lite" in x) == ("lite" in model)]
    else:
        models = [pinned] if pinned else GEMINI_MODELS
    if SPEND["calls"]:
        time.sleep(GEMINI_LIMITS["pause"])   # stay under the free per-minute limit
    last = None
    for m in models:
        if _skip(m) and len(models) > 1:
            last = last or RuntimeError(f"Gemini ({m}): used up or busy, skipped; no Gemini model free")
            continue
        body = json.dumps({"systemInstruction": {"parts": [{"text": system}]},
                           "contents": [{"role": "user", "parts": [{"text": user}]}],
                           # Gemini's thinking counts toward the output budget: leave room for it on top of the reply
                           "generationConfig": {"maxOutputTokens": min(max_tokens + GEMINI_THINK_ROOM, 65536),
                                                "temperature": 0.8}}).encode()
        req = urllib.request.Request(GEMINI_URL.format(model=m), data=body, method="POST", headers={
            "x-goog-api-key": key, "Content-Type": "application/json", "Accept": "application/json"})
        for attempt in range(4):
            try:
                with urllib.request.urlopen(req, timeout=300) as r:
                    raw, ctype = r.read(), r.headers.get("Content-Type", "")
                try:
                    data = json.loads(raw)
                except ValueError:
                    last = RuntimeError(f"Gemini ({m}) returned {ctype or 'no content type'}, not JSON: "
                                        f"{raw[:300].decode(errors='replace')!r}")
                    if attempt < 3:
                        time.sleep(10 * 2 ** attempt)
                        continue
                    break
                SPEND["calls"] += 1
                cand = (data.get("candidates") or [{}])[0]
                if cand.get("finishReason") == "MAX_TOKENS":
                    raise RuntimeError("free model: reply was cut off (batch too big)")
                text = "".join(p.get("text", "") for p in (cand.get("content") or {}).get("parts", []) if not p.get("thought"))
                if not text:
                    reason = cand.get("finishReason") or (data.get("promptFeedback") or {}).get("blockReason") or "empty reply"
                    raise RuntimeError(f"Gemini ({m}) gave no text: {reason}")
                return text
            except urllib.error.HTTPError as e:
                full = e.read().decode(errors="replace")
                detail = full[:300]
                if _used_up(e.code, full, m):
                    last = RuntimeError(f"Gemini 429 ({m}): today's free quota is used up")
                    break   # waiting does not bring a daily quota back: straight to the next model
                if e.code == 429 and attempt < 2:   # the per-minute limit: wait as long as Google says
                    time.sleep(min(_retry_delay(full) or float(e.headers.get("retry-after") or 0) or 20, 65))
                    continue
                if e.code in (500, 502, 503, 504) and attempt < 1:   # "high demand": one more try, then move on
                    time.sleep(float(e.headers.get("retry-after") or 0) or 20)
                    continue
                last = RuntimeError(f"Gemini {e.code} ({m}): {detail}")
                if e.code in (500, 502, 503, 504):
                    BUSY[m] = time.time() + BUSY_FOR   # every later call in this run goes straight to the next model
                if e.code in (429, 500, 502, 503, 504) or (e.code in (400, 404) and "model" in detail.lower()):
                    break   # overloaded, out of free quota or not available: try the next model
                raise last from e
            except NET_ERRORS as e:
                # a model that hangs (19 Nov: gemini-flash-latest timed out and the run died with the other model
                # untried) gets one more go, then the next model is asked
                last = RuntimeError(f"Gemini unreachable ({m}): {e}")
                if attempt < 1 and not isinstance(e, TimeoutError):   # a dropped line: once more
                    time.sleep(15)
                    continue
                BUSY[m] = time.time() + BUSY_FOR   # it hung for five minutes: not again this run
                break
    raise last or RuntimeError("no Gemini model available")


def _anthropic(system: str, user: str, max_tokens: int = 12000, model: str | None = None) -> str:
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not paid_ok():
        raise RuntimeError(PAID_OFF)
    if not key:
        raise RuntimeError("ANTHROPIC_API_KEY is not set (use --mock to test without it)")
    if ANTHROPIC_DOWN:
        raise RuntimeError(f"Anthropic API skipped: {ANTHROPIC_DOWN['why']}")
    body = json.dumps({
        # `or`, not a default arg: GitHub passes an unset repo variable as an empty string
        "model": model or model_id(),
        "max_tokens": max_tokens,
        "system": system,
        "messages": [{"role": "user", "content": user}],
    }).encode()
    headers = {"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"}
    workspace = (os.environ.get("ANTHROPIC_WORKSPACE_ID") or "").strip()
    if workspace:  # needed when the key belongs to the organisation rather than to one workspace
        headers["anthropic-workspace-id"] = workspace
    req = urllib.request.Request(API_URL, data=body, method="POST", headers=headers)
    # Retry only what is temporary: rate limits (429), server errors (5xx), overloaded (529), network drops
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                data = json.loads(r.read())
            break
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")[:500]
            if e.code in (429, 500, 502, 503, 504, 529) and attempt < 3:
                time.sleep(float(e.headers.get("retry-after") or 0) or 15 * 2 ** attempt)
                continue
            raise _anthropic_refusal(e.code, detail) from e
        except NET_ERRORS as e:
            if attempt < 3:
                time.sleep(15 * 2 ** attempt)
                continue
            raise RuntimeError(f"Anthropic API unreachable: {e}") from e
    use = data.get("usage") or {}
    pin, pout = _price(model or model_id())
    SPEND["usd"] += (use.get("input_tokens", 0) * pin + use.get("output_tokens", 0) * pout) / 1e6
    SPEND["calls"] += 1
    if data.get("stop_reason") == "max_tokens":
        raise RuntimeError("Anthropic API: reply was cut off at max_tokens (raise max_tokens)")
    return "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")


GEMINI_SEE_STRONG = ["gemini-flash-latest", "gemini-3.7-flash", "gemini-3.6-flash"]   # a second, stronger look
# before a "yes" verdict is believed: full Flash models only (a Lite model confirming a Lite model proves little)


def look_at(image: bytes, ask: str, strong: bool = False) -> str:
    """One picture and one question to a model that can see, at temperature 0 where the model allows it: the cheap
    one (Gemini Flash-Lite on the free tier, else Claude Haiku), or with `strong` the better one (the writer's Claude
    model, else Gemini Flash). The picture goes as a JPEG of at most 1024 px.
    Raises RuntimeError when no model could look."""
    import base64
    import io
    from PIL import Image
    with Image.open(io.BytesIO(image)) as im:
        im = im.convert("RGB")
        im.thumbnail((1024, 1024))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=85)
    b64 = base64.b64encode(buf.getvalue()).decode()
    errors = []

    def gemini() -> str | None:
        if not os.environ.get("GEMINI_API_KEY", "").strip() or SPEND["calls"] >= GEMINI_LIMITS["calls"] \
                or (os.environ.get("JUA_PROVIDER") or "").strip().lower() == "anthropic":
            return None
        body = {"contents": [{"role": "user", "parts": [{"inlineData": {"mimeType": "image/jpeg", "data": b64}},
                                                        {"text": ask}]}],
                "generationConfig": {"maxOutputTokens": 400 + GEMINI_THINK_ROOM, "temperature": 0,
                                     # a yes/no about a picture needs little reasoning: Gemini 3 thinks "high" by
                                     # default and a second look took eight minutes on 19 Nov
                                     "thinkingConfig": {"thinkingLevel": "low"}}}
        for m in (GEMINI_SEE_STRONG if strong else GEMINI_SEE_CHEAP):
            if _skip(m):
                continue
            try:
                return _look_gemini(body, m)
            except RuntimeError as e:
                errors.append(str(e)[:400])
        return None

    def claude() -> str | None:
        if not os.environ.get("ANTHROPIC_API_KEY", "").strip() or not paid_ok():
            return None
        if ANTHROPIC_DOWN:
            errors.append(f"Claude skipped: {ANTHROPIC_DOWN['why']}")
            return None
        model = model_id() if strong else CRITIC_MODEL
        body = {"model": model, "max_tokens": 400,
                "messages": [{"role": "user", "content": [
                    {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": b64}},
                    {"type": "text", "text": ask}]}]}
        if "haiku" in model:   # newer models refuse a temperature ("deprecated for this model", 8 Nov)
            body["temperature"] = 0
        try:
            return _look_anthropic(body)
        except RuntimeError as e:
            errors.append(str(e)[:400])
            return None

    # the cheap look runs on the free tier first; the strong look (rare: only to confirm a "yes") goes to Claude
    # first, because Gemini Flash took 5.5 minutes for one small picture on 8 Nov
    for attempt in ((claude, gemini) if strong else (gemini, claude)):
        got = attempt()
        if got is not None:
            return got
    if not strong:   # a confirming look stays with the stronger models; a first look may go to a free backup
        got = look_backup(b64, ask)
        if got is not None:
            return got
    raise RuntimeError("no model could look at the picture: " + ("; ".join(errors) or
                                                                 "Gemini used up or busy, and no free backup could see"))


NO_THINK_LEVEL: set[str] = set()   # models that refused thinkingConfig.thinkingLevel (asked again without it)


def _look_gemini(body: dict, model: str) -> str:
    key = os.environ["GEMINI_API_KEY"].strip()
    if model in USED_UP:
        raise RuntimeError(f"Gemini 429 ({model}): today's free quota is used up")
    if model in NO_THINK_LEVEL and "thinkingConfig" in body.get("generationConfig", {}):
        body = {**body, "generationConfig": {k: v for k, v in body["generationConfig"].items() if k != "thinkingConfig"}}
    if SPEND["calls"]:
        time.sleep(GEMINI_LIMITS["pause"])   # the same free per-minute limit as the writer
    req = urllib.request.Request(GEMINI_URL.format(model=model), data=json.dumps(body).encode(), method="POST",
                                 headers={"x-goog-api-key": key, "Content-Type": "application/json"})
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=180) as r:
                data = json.loads(r.read())
            SPEND["calls"] += 1
            cand = (data.get("candidates") or [{}])[0]
            text = "".join(p.get("text", "") for p in (cand.get("content") or {}).get("parts", []) if not p.get("thought"))
            if not text:
                raise RuntimeError(f"Gemini gave no text: {cand.get('finishReason') or 'empty reply'}")
            return text
        except urllib.error.HTTPError as e:
            full = e.read().decode(errors="replace")
            detail = full[:400]
            if _used_up(e.code, full, model):
                raise RuntimeError(f"Gemini 429 ({model}): today's free quota is used up") from e
            if e.code == 400 and re.search(r"thinking", full, re.I) and model not in NO_THINK_LEVEL:
                NO_THINK_LEVEL.add(model)   # an older model without thinking levels: the same question, plainly
                return _look_gemini(body, model)
            if e.code in (429, 500, 502, 503, 504) and attempt == 0:
                time.sleep(min(_retry_delay(full) or float(e.headers.get("retry-after") or 0) or 20, 65))
                continue
            if e.code in (500, 502, 503, 504):
                BUSY[model] = time.time() + BUSY_FOR
            raise RuntimeError(f"Gemini {e.code} ({model}): {detail}") from e
        except (*NET_ERRORS, ValueError) as e:
            if attempt == 0 and not isinstance(e, TimeoutError):
                time.sleep(15)
                continue
            if isinstance(e, (*NET_ERRORS,)):
                BUSY[model] = time.time() + BUSY_FOR
            raise RuntimeError(f"Gemini unreachable ({model}): {e}") from e
    raise RuntimeError("Gemini: no answer")


def _look_anthropic(body: dict) -> str:
    if not paid_ok():
        raise RuntimeError(PAID_OFF)
    headers = {"x-api-key": os.environ["ANTHROPIC_API_KEY"].strip(), "anthropic-version": "2023-06-01",
               "content-type": "application/json"}
    workspace = (os.environ.get("ANTHROPIC_WORKSPACE_ID") or "").strip()
    if workspace:
        headers["anthropic-workspace-id"] = workspace
    req = urllib.request.Request(API_URL, data=json.dumps(body).encode(), method="POST", headers=headers)
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=180) as r:
                data = json.loads(r.read())
            use = data.get("usage") or {}
            pin, pout = next((v for k, v in PRICES.items() if k in body["model"]), max(PRICES.values()))
            SPEND["usd"] += (use.get("input_tokens", 0) * pin + use.get("output_tokens", 0) * pout) / 1e6
            SPEND["calls"] += 1
            return "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")[:400]
            if e.code in (429, 500, 502, 503, 504, 529) and attempt == 0:
                time.sleep(float(e.headers.get("retry-after") or 0) or 15)
                continue
            raise _anthropic_refusal(e.code, detail) from e
        except (*NET_ERRORS, ValueError) as e:
            if attempt == 0:
                time.sleep(15)
                continue
            raise RuntimeError(f"Anthropic API unreachable: {e}") from e
    raise RuntimeError("Anthropic API: no answer")


def _tidy_json(raw: str) -> str:
    fixed = re.sub(r",\s*([}\]])", r"\1", raw)                         # trailing commas
    return fixed.replace("\u201c", '\\"').replace("\u201d", '\\"')      # smart quotes used as JSON quotes inside strings


def extract_json(text: str) -> dict:
    """Parse the model's JSON even if it wrapped it in a code fence, added trailing commas or smart quotes, or wrote
    something after it (a second object, a note with a brace in it: "Extra data", 22 Nov). The first whole object
    wins."""
    starts = [m.start() for m in re.finditer(r"\{", text)][:8]
    if not starts:
        raise ValueError("model returned no JSON")
    decoder = json.JSONDecoder()
    for at in starts:
        for raw in (text[at:], _tidy_json(text[at:])):
            try:
                got, _ = decoder.raw_decode(raw)
            except ValueError:
                continue
            if isinstance(got, dict):
                return got
    m = re.search(r"\{.*\}", text, re.S)   # the whole span as before; its error is the one to report
    raw = m.group(0) if m else text
    try:
        return json.loads(raw)
    except ValueError:
        return json.loads(_tidy_json(raw))


def _fits(line: str) -> bool:
    plain = line.replace("*", "")
    return len(plain) <= 72 and len(plain.split()) <= 12


def _credit_after(line: str, outlet: str, verb: str = "reports") -> str | None:
    """'Fact.' → 'Fact, Outlet reports.' The fact comes first, where a viewer decides in two seconds whether to stay;
    the credit stays in the same sentence. None when the line ends in a question or exclamation."""
    body = line.rstrip()
    if not body or body[-1] in "?!":
        return None
    return f"{body.rstrip('.').rstrip()}, {outlet} {verb}."


def _allegation(post: dict) -> bool:
    """The post says someone did wrong (arrested, charged, fraud, bribes...): then whose report it is must be said."""
    return bool(guard.CRIME_WORDS.search(guard._all_text(post)))


def attribute_single_source(post: dict) -> dict:
    """Credits stay out of the post: the source of every post is in its Sources comment. The exception is an
    allegation resting on one outlet: there the outlet is named after the fact ("..., Capital FM reports."), because
    we repeat their report, we do not assert it as our own finding. Our own verified data (a bank fact) is exempt.
    The credit goes after the fact, not before it: the first words decide whether people stay."""
    if isinstance(post.get("material"), dict) and post["material"].get("kind") == "bank":
        return post
    if not _allegation(post):
        return post
    outlets = []
    for x in post.get("source_links") or []:
        name = str(x.get("outlet", "")).strip() if isinstance(x, dict) else ""
        if name and name.lower() not in [o.lower() for o in outlets]:
            outlets.append(name)
    if len(outlets) != 1:
        return post
    name = outlets[0]
    cap = str(post.get("caption") or "")
    if cap and name.lower() not in cap.lower()[:160] and not re.search(r"\b(reports?|reported|according to)\b", cap[:160], re.I):
        first, sep, rest = cap.partition("\n")
        credited = _credit_after(first, name)
        post["caption"] = (credited + sep + rest) if credited else f"{name} reports: {cap}"
    beats = post.get("beats")
    if isinstance(beats, list) and beats and isinstance(beats[0], str) and name.lower() not in beats[0].lower() \
            and not re.search(r"\b(reports?|reported|according to)\b", beats[0], re.I):
        credited = _credit_after(beats[0], name)
        if credited and _fits(credited):
            post["beats"] = [credited] + beats[1:]
    return post


ATTRIBUTION = re.compile(r"^\s*([A-Z][\w&'.\- ]{2,40}?)\s+(reports?|reported|says?|said|confirms?|confirmed)\s*:\s*")


def tidy_beats(post: dict) -> dict:
    """The writer likes to open the Reel and the caption with "<Outlet> reports: ...". That spends the first two
    seconds on a name, and it often pushes a Reel line over the 72-character limit, which models cannot count. The
    source is in the Sources comment, so the leading credit is dropped. On an allegation the credit is needed: it
    moves to the end of the line ("..., Outlet reports.") when that fits. Nothing else is touched."""
    keep = _allegation(post)
    beats = post.get("beats")
    out = beats if not isinstance(beats, list) else []
    for b in beats if isinstance(beats, list) else []:
        if isinstance(b, str):
            m = ATTRIBUTION.match(b)
            rest = b[m.end():] if m else ""
            if m and rest:
                rest = rest[0].upper() + rest[1:]
                credited = _credit_after(rest, m.group(1).strip(), m.group(2)) if keep else None
                if credited and _fits(credited):
                    b = credited
                elif not keep or not _fits(b):
                    b = rest
        out.append(b)
    cap = post.get("caption")
    if isinstance(cap, str) and not keep:
        m = ATTRIBUTION.match(cap)
        if m and cap[m.end():]:
            cap = cap[m.end()][0].upper() + cap[m.end() + 1:]
    return {**post, "beats": out, **({"caption": cap} if isinstance(cap, str) else {})}


def _merge(slots: list[dict], drafted: list[dict]) -> list[dict]:
    """Model output fills content; the plan keeps control of id/template/bg/time/group."""
    by_id = {d.get("id"): d for d in drafted}
    table = news.refs()   # headline ids the writer cited -> the real article links
    out = []
    # a report the writer lists must be one the system collected (or the plan's own): on 29 Nov it added an
    # "Auditor-General report" with a made-up link, and the Sources comment printed it under the post
    known = {str(x.get("link") or ""): x for x in table.values()}
    for s in slots:
        d = {k: v for k, v in by_id.get(s["id"], {}).items() if k != "researched"}   # only a person sets that
        if "source_links" in d:
            ours = {**known, **{str(x.get("link") or ""): x for x in s.get("source_links") or [] if isinstance(x, dict)}}
            ours.pop("", None)
            listed = d.pop("source_links")
            listed = listed if isinstance(listed, list) else []
            # a kept report carries the outlet and headline it was collected with, never the writer's own wording:
            # "Auditor-General" written beside a real People Daily link would pass as a backed source (29 Nov review)
            kept, gone = {}, []
            for x in listed:
                real = ours.get(str(x.get("link") or "")) if isinstance(x, dict) else None
                if real:
                    kept.setdefault(real["link"], {"outlet": real.get("outlet", ""), "title": real.get("title", ""),
                                                   "link": real["link"], "published": str(real.get("published") or "")[:10]})
                else:
                    gone.append(x)
            kept = list(kept.values())
            if gone:
                print(f"  sources for {s['id']}: left out {len(gone)} the writer listed but no collected report backs: "
                      + "; ".join(str(x.get("outlet") if isinstance(x, dict) else x)[:40] for x in gone))
            if kept:
                d["source_links"] = kept
        locked = {k: s[k] for k in ("id", "template", "bg", "lane", "publish_at", "size", "group", "n", "total", "series", "remember", "hot", "beat", "angle", "avoid", "breaking", "source_links", "version", "fix") if k in s}
        out.append(tidy_beats(attribute_single_source(material.lock(news.resolve({**d, **locked}, table), s))))
    return out


# Rehearsal-only stand-ins for templates the launch set doesn't include. Fictional and labelled as samples:
# never published (mock weeks run with --dry-run), never real claims about real people.
MOCK_SAMPLES = {
    "promise": {
        "template": "promise", "who": "Sample Name, County Governor", "promise": "Every ward will have a working health centre within two years.",
        "said": "Campaign rally, 2022 (sample)", "verdict": "stalled", "measure": "4 of 30",
        "reality": "Rehearsal sample, not real data: four of thirty planned ward health centres are open, says the county's own report.",
        "proof": ["The county budget funded 30 centres.", "Less than a fifth of that money was spent.", "Four centres had opened by June."],
        "ask": "Where are the other 26?", "source": "Rehearsal sample: not real data", "message": "A promised health centre in every ward is stalled at 4 of 30.",
        "action": "Ask your MCA at the next public participation where the other 26 are",
        "where": "Sample County", "when": "June 2026",
        "caption": "Promise Tracker (rehearsal sample). Share this with someone in your ward.\n\n#KenyaOnRecord",
    },
    "kumbuka": {
        "template": "kumbuka", "date": "1 January 2000", "event": "Rehearsal sample: an *event* the state wants us to forget",
        "facts": ["Sample fact one, attributed to its source.", "Sample fact two, attributed to its source."],
        "status": "Rehearsal sample, not real data: no one has been charged.", "ask": "Hatutasahau.",
        "source": "Rehearsal sample: not real data", "message": "Rehearsal sample.", "photo_query": "candles at night",
        "action": "Share this with someone who was there, so the date isn't forgotten",
        "who": "Sample agency (rehearsal)", "where": "Nairobi",
        "caption": "Hatutasahau (rehearsal sample). Share this.\n\n#KenyaOnRecord",
    },
    "scorecard": {
        "template": "scorecard", "who": "Sample Name", "office": "Member of Parliament (sample)",
        "checks": [{"test": "Kept their key promise", "result": "fail", "note": "Rehearsal sample: the promised road is unfinished."},
                   {"test": "Court cases", "result": "pass", "note": "Rehearsal sample: none on record."},
                   {"test": "Divisive statements", "result": "unclear", "note": "Rehearsal sample: one disputed clip."}],
        "verdict": "Rehearsal sample: judge the record, then decide.", "source": "Rehearsal sample: not real data",
        "message": "Rehearsal sample.", "photo_query": "Kenya parliament building",
        "action": "Read their record on parliament.go.ke before you vote",
        "where": "Sample Constituency", "when": "2022-2026",
        "caption": "The Chapter Six Test (rehearsal sample). Share this.\n\n#KenyaOnRecord",
    },
}


for _s in MOCK_SAMPLES.values():   # every civic post declares side, tone and what it means for Kenyans
    if "message" in _s:
        _s.setdefault("side", "government")
        _s.setdefault("tone", "criticism")
        _s.setdefault("impact", "Taxpayers fund it: Sh1 billion a year that could pay 2,000 nurses.")


def mock_draft(slots: list[dict]) -> dict:
    """Offline stand-in for testing: reuses the launch posts for each template."""
    library = {}
    for p in json.loads((HERE / "content" / "posts.json").read_text(encoding="utf-8"))["posts"]:
        library.setdefault(p["template"], p)
    for tpl, sample in MOCK_SAMPLES.items():
        library.setdefault(tpl, sample)
    posts = []
    for s in slots:
        base = {k: v for k, v in library.get(s["template"], {}).items() if k not in {"id", "bg", "size"}}
        posts.append({**base, "id": s["id"]})
    return {"posts": posts, "scripts": {
        "radio": "Mock radio script.", "voice_note": "Mock voice note.",
        "sms": "Usiibiwe: Ukipata SMS ya 'pesa kimakosa', angalia salio lako la M-PESA kwanza. Usitume PIN.",
        "reels": "Mock reels voice-over."}}


CRITIC_BAR = 8.0    # under this, one rewrite with the editor's note
WEAK_FLOOR = 7.0
CRITIC_SLACK = 0.25  # dollars the critic may go past the budget: scoring every post is not optional    # still under this after the rewrite: held back, never sent for approval
CRITIC_RUBRIC = """You are the toughest editor at a Kenyan news desk whose readers are well informed. Score each post 1-10 on:
- hook: would a 22-year-old in Nairobi stop scrolling within 2 seconds? does it say what Kenyans are already
  thinking, instead of teaching from above?
- send: is there an obvious person they'd DM this to? (sends drive reach)
- clarity: a stranger can say exactly what this post is about from the headline alone (plain topic words,
  no vague teaser headlines, no jargon), one idea only
- fresh: not generic advice they've seen 100 times; a real angle, a real Kenyan detail
- voice: reads like a sharp, well-informed Kenyan editor: plain English, complete and correct sentences, no
  fragments, no forced jokes or sarcasm, no slogans. Anything that reads half-literate or like a meme caption
  scores 4 or lower; so does explaining basics an informed adult already knows
- craft: every word earns its place; the payoff lands
- picture: do the `photo_query` scene and the headline ALONE deliver the `message` in one second? (a generic or
  decorative scene scores low; a concrete, real scene that IS the message scores high)
- demand: is this a story Kenyans are on right now (high in WHAT KENYA IS ON), or a deadline/anniversary that
  matters? A topic nobody is talking about scores low however well it is written. A news post's `beat` is its lane,
  and its demand is judged inside that lane: a "sport" post on whether Kenyans who follow sport are on it now
  (Kenyan athletes and teams, Harambee Stars, and the European clubs and leagues millions of Kenyans follow); a
  "life" post on whether it touches daily life now (prices, services, jobs, safety, health, showbiz). The list
  below is mostly politics and is NOT the yardstick for those lanes: never mark a sport or life post down for not
  being political or not being on it. EXCEPTION: everyday series
  (Kenya at its best, Built in Kenya, The Real Price, Guess the Price, Myth or Fact) and scam alerts are scored on
  whether Kenyans care about it in daily life (a place worth visiting, a price they pay, a scam that is going
  round), not on whether it is in this week's news: evergreen is right for them
- impact: does it say plainly, with numbers where they exist, what this changes for an ordinary Kenyan (pocket,
  services, rights, safety, vote)? Repeating the headline without its effect on people scores low
- fair: would the same post read the same if the other side had done it? credit and criticism both with proof,
  sarcasm at the decision or record, never an insult or our own verdict of guilt
- action: the last beat is a question the viewer can answer in the comments about their own life ("Did you pay
  anything for your KRA PIN?"); accountability posts carry a concrete, lawful demand to a named office ("KeNHA
  must ...") in the beat before it. A demand on good news, a web address as the last beat, a plea, a vague question
  ("where is the money?") or "stay informed" scores low.
  Showcase posts (a place, a finished project) score on whether people would save or share them with pride
- hold: would they watch to the end? does beat 1 tell the whole news in one sentence so the first second stops
  the scroll, and does each beat add a new fact (record, stakes, question)? fragments or filler beats score low
- human: would a Kenyan reader believe a person wrote this? Machine tells score low: a line with no number, name,
  place or date that could sit under any story ("Graft slows down our economic growth."), textbook phrasing ("It
  stands as the second highest peak across Africa"), labels and set phrases ("What it means for you:"), a closing
  question worded like every other post's, invented or stacked hashtags. Two or more tells: 5 or lower
Be strict: 7 is good, 9 is exceptional, 10 is rare. Return ONLY JSON:
{"scores": [{"id": "...", "hook": n, "send": n, "clarity": n, "fresh": n, "voice": n, "craft": n, "picture": n, "hold": n, "demand": n, "action": n, "fair": n, "impact": n, "human": n,
             "note": "the single most important fix, in one sentence"}]}"""


# ---------------------------------------------------------------------------
# The brand this run writes for (brands.py). Kenya on Record keeps every rule above. Another brand brings its own
# identity, voice and scope (writer.md in its folder) on top of the shared craft rules, its own news briefs
# (brand.json "hot_briefs") and a note for the editor (brand.json "critic_note").
# ---------------------------------------------------------------------------
GENERIC_SECTIONS = ("CLEAN, NOT CHILDISH", "FACTS", "WHAT TRENDS", "SAY WHAT IT IS", "ATTRACT", "URGENT, NOT PARAGRAPHS",
                    "REELS ARE SCRIPTS", "SOUND HUMAN")
HEADING = re.compile(r"^[A-Z][A-Z0-9 ,'&/+-]{3,}(?=$|[ :(])")
KOR_BRAND_RULES = BRAND_RULES


def rules_section(text: str, name: str) -> str:
    """One section of the rules: its heading line and everything up to the next heading."""
    lines, out = text.splitlines(), []
    for line in lines:
        if out and HEADING.match(line):
            break
        if out or line.startswith(name):
            out.append(line)
    return "\n".join(out).strip()


def apply_brand() -> None:
    global BRAND_RULES, HOT_BRIEFS, REWRITE_RULES, CRITIC_RUBRIC
    if brands.MAIN:
        return
    b = brands.brand()
    own = brands.HOME / "writer.md"
    if own.exists():
        BRAND_RULES = (own.read_text(encoding="utf-8").strip() + "\n\n"
                       + "\n\n".join(x for x in (rules_section(KOR_BRAND_RULES, n) for n in GENERIC_SECTIONS) if x))
    HOT_BRIEFS = {**HOT_BRIEFS, **(b.get("hot_briefs") or {})}
    name = str(b.get("name") or "").upper()
    if name:
        REWRITE_RULES = REWRITE_RULES.replace("KENYA ON\nRECORD", name)
    if b.get("critic_note"):
        CRITIC_RUBRIC = CRITIC_RUBRIC.replace("Be strict:", str(b["critic_note"]).strip() + "\nBe strict:", 1)


apply_brand()


def _demand_context() -> str:
    try:
        import demand
        return demand.prompt_block()
    except Exception:
        return ""


# What the editor needs to judge a post is its words and its picture. The rest (the stories to avoid, every quote's
# paragraph, links, file paths, ids from Meta) doubled the call: on 29 Nov one post was 5,090 characters, the call
# was over Groq's free per-minute limit, and four news posts went to your phone unscored.
CRITIC_SKIP = {"status", "guard", "publish_at", "bg", "seed", "avoid", "quotes", "source_links", "photo_file",
               "photo_source", "shot_info", "track_credit", "tg_msg", "decided_at", "drafted_at", "published_at",
               "ig_id", "fb_id", "story_id", "fb_story_id", "tt_error", "yt_id", "replaced_by", "version", "fix",
               "photo_checked", "extra_photos", "speaker_shot", "footage_quote", "critic", "auto", "missed_why",
               "closed_why", "auto_why", "score_tries", "material", "person_file",
               # the writer sometimes adds its own `demand` (the story's place on the list, or a sentence). The editor
               # scores a criterion of the same name and copied it: a story second on the list got 2/10 for demand
               # (29 Nov evening: "Match the demand score to item 2 from the news list (demand: 2)")
               "demand"}


def critic_view(p: dict) -> dict:
    """The post as the editor reads it: its words, its picture, and which reports it rests on (by headline)."""
    out = {k: v for k, v in p.items() if k not in CRITIC_SKIP}
    reports = [f"{x.get('outlet', '')}: {x.get('title', '')}" for x in p.get("source_links") or [] if isinstance(x, dict)]
    if reports:
        out["reports"] = reports[:4]
    if isinstance(p.get("material"), dict):
        out["material"] = {k: p["material"].get(k) for k in ("kind", "title", "outlet") if p["material"].get(k)}
    return out


def critique(posts: list[dict]) -> dict[str, dict]:
    """Scores posts against the masterpiece rubric. Returns {id: {..scores, avg, note}}."""
    payload = [critic_view(p) for p in posts]
    scores = []
    for i in range(0, len(payload), 4):
        part = payload[i:i + 4]
        body = json.dumps(part, ensure_ascii=False)
        if not can_afford(len(body) // 3 + 900, 150 * len(part), critic_model(), slack=CRITIC_SLACK):
            break
        try:   # about 250 tokens a score: room for the reply, small enough for Groq's free limit
            scores += extract_json(call_claude(CRITIC_RUBRIC + _demand_context(), body, max_tokens=700 + 350 * len(part),
                                               model=critic_model())).get("scores", [])
        except (ValueError, RuntimeError) as e:   # a failed score never blocks the week
            print(f"  critic batch skipped: {e}")
    out = {}
    for s in scores:
        keys = ("hook", "send", "clarity", "fresh", "voice", "craft", "picture", "hold", "demand", "action", "fair", "impact",
                "human")
        vals = [float(s[k]) for k in keys if isinstance(s.get(k), (int, float))] or [0.0]
        out[s.get("id")] = {**{k: s.get(k) for k in keys}, "avg": round(sum(vals) / len(vals), 1), "note": s.get("note", "")}
    return out


def elevate(week_label: str, slots: list[dict], lanes: dict, posts: list[dict]) -> list[dict]:
    """Critic pass: anything under the bar gets one rewrite with the critic's notes, then is re-scored."""
    scores = critique(posts)
    # only posts the critic actually scored can be judged weak (a skipped critic batch never blocks the week)
    weak = [p for p in posts if p["id"] in scores and scores[p["id"]]["avg"] < CRITIC_BAR and p.get("status") != "needs_human"]
    if weak and can_afford(6000 + 900 * len(weak), 700 * len(weak)):
        system, _ = build_prompt(week_label, slots, lanes, [])
        notes = "\n".join(f"{p['id']} (avg {scores[p['id']]['avg']}): {scores[p['id']]['note']}" for p in weak)
        ask = ("An editor scored these posts below our bar. Rewrite each one to fix the note, keeping id, template "
               "and every required field. Make it genuinely better, not just different. Return JSON {\"posts\": [...]}.\n\n"
               + notes + "\n\nPosts:\n" + json.dumps(weak, ensure_ascii=False))
        got = []
        for i in range(0, len(weak), 3):
            part = weak[i:i + 3]
            part_ask = ask.split("\n\nPosts:\n")[0] + "\n\nPosts:\n" + json.dumps(part, ensure_ascii=False)
            try:
                got += extract_json(call_claude(system, part_ask, max_tokens=9000)).get("posts", [])
            except (ValueError, RuntimeError) as e:
                print(f"  rewrite batch skipped: {e}")
        rewritten = _merge([s for s in slots if s["id"] in {p["id"] for p in got}], got)
        checked = {r.id: r for r in guard.check_all(rewritten)}
        better = {p["id"]: p for p in rewritten if checked[p["id"]].ok}
        if better:
            rescored = critique(list(better.values()))
            for pid, p in better.items():
                if rescored.get(pid, {}).get("avg", 0) > scores[pid]["avg"]:  # keep a rewrite only if it scores higher
                    p["status"], p["guard"] = "drafted", {"errors": [], "warnings": checked[pid].warnings}
                    posts = [p if q["id"] == pid else q for q in posts]
                    scores[pid] = rescored[pid]
    for p in posts:
        if p["id"] in scores:
            p["critic"] = scores[p["id"]]
            # weak content is not our way: still under the floor after a rewrite, it never reaches your phone
            if scores[p["id"]]["avg"] < WEAK_FLOOR and p.get("status") == "drafted":
                p.setdefault("guard", {"errors": [], "warnings": []})["errors"] = (
                    p.get("guard", {}).get("errors", []) + [f"weak: editor scored {scores[p['id']]['avg']}/10. {scores[p['id']]['note']}"])
    return posts


REPAIR_ROUNDS = 3


def has_content(p: dict) -> bool:
    """True when the writer produced something the owner can read and judge."""
    return bool(p.get("message") or p.get("line") or p.get("headline") or p.get("beats") or p.get("caption"))


VOICE_RULES = """You edit the script (beats) of a Kenyan news Reel so it delivers the message as it was said.
You are given the script and the direct quotes its reports printed, each with the speaker the report names.
Rework the script so ONE beat gives the most telling quote in the speaker's own words, written exactly as:
  Speaker: “exact words”
- Speaker is the name as the report gives it, with a short role ONLY as the report's own paragraph states it (given
  after each quote), so a viewer knows who is talking (e.g. "President Ruto", "Treasury CS Mbadi", "Kepsa's Ms Kagiri").
  Never guess a role. No other text on that beat.
- The words are copied EXACTLY as printed: a run of consecutive words from ONE quote. You may start or stop inside the
  quote; never change, add, translate, or join words, never use "..." or an ellipsis. At most 24 words.
- Keep 3 or 4 beats. The last beat stays the question to the viewer.
- OPEN WITH THE QUOTE when the words are 14 or fewer and punchy on their own, and the speaker is the person the story
  is about (the one in the news, not a commentator): beat 1 is the quote line, and beat 2 is the news in one plain
  sentence of at most 12 words that says what happened, so nobody reads the words without their context. A
  politician's own words, said as they were, stop a scroll better than our summary of them.
- Otherwise beat 1 stays the news in one plain sentence, and the quote goes where the words carry the story (usually
  beat 2).
- Choose the quote that says the most in the fewest words. If none of the quotes is about this story, change nothing.
Return ONLY JSON: {"beats": ["...", "..."], "quote_used": true or false}"""


def add_voices(posts: list[dict], get=None, call=None) -> list[dict]:
    """News posts deliver people's own words: the quotes printed in each post's reports are collected (quotes.py)
    and kept on the post (`quotes`, which guard.py checks every quoted span against), and the writer puts the most
    telling one into the script, word for word. A post whose reports quote nobody is left as it was."""
    import quotes
    call = call or call_claude
    for p in posts:
        if not p.get("hot") or not isinstance(p.get("beats"), list) or not p.get("source_links"):
            continue
        try:
            found = quotes.collect(p, get=get)
        except Exception as e:
            print(f"  quotes for {p.get('id')} not collected: {e}")
            continue
        p["quotes"] = found
        if not found:
            print(f"  quotes for {p.get('id')}: none in its reports")
            continue
        listed = "\n".join(f'- {q["speaker"]} ({q["outlet"]}): “{q["text"]}”\n  the report: {q.get("context", "")}' for q in found)
        try:
            got = extract_json(call(VOICE_RULES, f"SCRIPT:\n{json.dumps(p['beats'], ensure_ascii=False)}\n\nQUOTES:\n{listed}",
                                    max_tokens=1500))
        except Exception as e:
            print(f"  quote pass for {p.get('id')} skipped: {e}")
            continue
        new = got.get("beats")
        if not got.get("quote_used") or not isinstance(new, list) or not 3 <= len(new) <= 4:
            print(f"  quote pass for {p.get('id')}: no quote fits the story")
            continue
        if quotes.problem(" ".join(map(str, new)), found):   # not word for word: the old script stands
            print(f"  quote pass for {p.get('id')} dropped: {quotes.problem(' '.join(map(str, new)), found)}")
            continue
        print(f"  quote for {p.get('id')}: {next((b for b in new if guard.quote_beat(b)), '')[:100]}")
        p["beats"] = new
    return posts


def repair(week_label: str, slots: list[dict], lanes: dict, posts: list[dict], reports: list) -> tuple[list, list]:
    """Sends failing posts back with the exact errors (e.g. "'cta' is 53 chars (max 50)"), up to REPAIR_ROUNDS.
    A post that still fails is left for a human; nothing broken is ever sent for approval."""
    system = None
    for _ in range(REPAIR_ROUNDS):
        failing = [r for r in reports if not r.ok]
        if not failing:
            break
        if not can_afford(5000 + 900 * len(failing), 700 * len(failing)):
            break
        if system is None:
            system, _ = build_prompt(week_label, slots, lanes, [])
        fix = "\n".join(f"{r.id}: {'; '.join(r.errors)}" for r in failing)
        ask = ("These posts failed checks. Fix every listed problem; when a field is too long, count the characters "
               "and come in clearly under the limit. Return JSON {\"posts\": [...]} with ONLY the fixed posts, "
               "same ids, all fields present:\n" + fix + "\n\nPosts:\n" +
               json.dumps([p for p in posts if p["id"] in {r.id for r in failing}], ensure_ascii=False))
        try:
            fixed = extract_json(call_claude(system, ask)).get("posts", [])
        except (ValueError, RuntimeError) as e:  # a bad reply costs a round, never the whole week
            print(f"  repair round failed: {e}")
            continue
        fixed_by_id = {p.get("id"): p for p in _merge([s for s in slots if s["id"] in {r.id for r in failing}], fixed)}
        posts = [fixed_by_id.get(p["id"], p) for p in posts]
        reports = guard.check_all(posts)
    return posts, reports


def _taken_block(done: list[dict]) -> str:
    """Stories already written this week, so no two posts tell the same story."""
    lines = [f"- {p.get('message') or p.get('line') or p.get('headline') or p.get('claim') or p.get('promise') or p.get('question') or ''}"
             for p in done if not p.get("n")]
    lines = [ln for ln in lines if len(ln) > 3]
    return ("\nALREADY WRITTEN THIS WEEK (pick different stories; never two posts on the same topic):\n" + "\n".join(lines) + "\n") if lines else ""


def _draft_batch(week_label: str, batch: list[dict], lanes: dict, examples: list[dict], done: list[dict] | None = None) -> list[dict]:
    """One writer call. If the reply is cut off (a big carousel with Reel beats), the batch is halved and retried,
    so a long batch costs one extra call instead of the whole run."""
    system, user = build_prompt(week_label, batch, lanes, examples, scripts=False)
    system += _taken_block(done or [])
    try:
        return extract_json(call_claude(system, user, max_tokens=12000)).get("posts", [])
    except RuntimeError as e:
        if "cut off" not in str(e) or len(batch) < 2:
            raise
        half = len(batch) // 2
        print(f"  reply cut off for {len(batch)} posts: drafting them in two halves")
        first = _draft_batch(week_label, batch[:half], lanes, examples, done)
        return first + _draft_batch(week_label, batch[half:], lanes, examples, (done or []) + first)


SERIES_TAGS = {"#setitstraight", "#promisetracker", "#followthemoney", "#sautiyamwananchi", "#chaptersixtest",
               "#hatutasahau", "#tazamahii", "#yoursay", "#usiibiwe"}


def boost_hashtags(posts: list[dict], live: list[str] | None = None) -> list[dict]:
    """Rides the live Kenyan hashtags: when a post is about the people/places a live X hashtag is about, that
    hashtag goes into the caption (replacing our own series tag if the caption is full). Insults and campaign
    slogans are never used, however hard they trend."""
    import demand
    import radar
    live = [t for t in (live if live is not None else radar.hashtags(20)) if not guard.PARTISAN_TAG.search(t)]
    for p in posts:
        cap = str(p.get("caption") or "")
        if not cap or p.get("n") or p.get("status") == "needs_human":
            continue
        text_names = demand.names(" ".join(str(v) for k, v in p.items() if isinstance(v, str) and k not in {"source", "id"}))
        tags = re.findall(r"#\w+", cap)
        have = {t.lower() for t in tags}
        hit = next((t for t in live if t.lower() not in have and demand.names(t) & text_names), None)
        if not hit:
            continue
        if len(tags) >= 3:
            drop = next((t for t in tags if t.lower() in SERIES_TAGS), None)
            if not drop:
                continue
            cap = re.sub(rf"\s*{re.escape(drop)}\b", "", cap)
        cap = cap.replace("#KenyaOnRecord", f"{hit} #KenyaOnRecord") if "#KenyaOnRecord" in cap else f"{cap.rstrip()} {hit}"
        p["caption"], p["trend"] = cap, hit
    return posts


TAKEN: list[dict] = []   # posts already in the week (kept through a remake): set by pipeline.draft


def draft_week(week_label: str, slots: list[dict], lanes: dict, mock: bool = False) -> tuple[list[dict], dict]:
    guard.VERIFY_LINKS = not mock   # a real run opens every source link once; an invented one goes back for a rewrite
    HAND = {"scorecard": "The Chapter Six Test grades a real person: it is written by hand from a researched record, "
                         "never drafted automatically",
            "promise": "The Promise Tracker names a real promise and says it was not kept: the promise and its source "
                       "must be researched by a person, never invented by the writer to fit a headline"}
    held = [(s, HAND[s["template"]]) for s in slots if s["template"] in HAND and not mock]
    slots = [s for s in slots if not (s["template"] in HAND and not mock)]
    import mtaa
    street = [s for s in slots if s["template"] in mtaa.TEMPLATES]
    if street:   # Mtaa Mode: the chart is built from YouTube, the skits have their own writer, checks and editor
        slots = [s for s in slots if s["template"] not in mtaa.TEMPLATES]
        own, own_held = mtaa.draft(street, mock=mock, taken=TAKEN)
        own_reports = guard.check_all(own)
        for p, r in zip(own, own_reports):
            # a post that fails a check still goes to Telegram marked with what failed; only an empty slot is held
            p["status"] = "drafted" if (r.ok or (p.get("messages") or p.get("songs"))) else "needs_human"
            p["guard"] = {"errors": r.errors, "warnings": r.warnings}
        own += [{**s, "status": "needs_human", "guard": {"errors": [why], "warnings": []}} for s, why in own_held]
        if not slots:
            return own + [{**s, "status": "needs_human", "guard": {"errors": [why], "warnings": []}} for s, why in held], {}
    if not mock:   # the series that must never be invented get their real material first, or are held
        slots, more = material.attach(slots)
        held += more
        for s, why in held:
            print(f"::notice::held {s['id']}: {why}")
        for s in slots:
            if s.get("material"):
                print(f"::notice::{s['id']} built on: {s['material'].get('title') or s['material'].get('name')}")
    if mock:
        result = mock_draft(slots)
    else:
        examples = json.loads((HERE / "content" / "posts.json").read_text(encoding="utf-8"))["posts"][:3]
        result = {"posts": [], "scripts": {}}
        for batch in batches(slots, size=6 if provider() == "gemini" else 4):
            result["posts"] += _draft_batch(week_label, batch, lanes, examples, TAKEN + result["posts"])
        result["scripts"] = write_scripts(week_label, result["posts"])

    posts = _merge(slots, result.get("posts", []))
    if not mock:
        posts = add_voices(posts)   # people's exact words from the reports, before the checks
    reports = guard.check_all(posts)
    if not mock:
        posts, reports = repair(week_label, slots, lanes, posts, reports)

    for p, r in zip(posts, reports):
        # a post that fails a check still goes to Telegram, marked with what failed, for the owner to decide;
        # auto-approval never takes it (auto_ok refuses any post with guard errors). Only a slot with nothing
        # written at all stays needs_human.
        p["status"] = "drafted" if (r.ok or has_content(p)) else "needs_human"
        p["guard"] = {"errors": r.errors, "warnings": r.warnings}
    if not mock:
        posts = elevate(week_label, slots, lanes, posts)
        try:
            posts = boost_hashtags(posts)
        except Exception as e:   # trend data missing never blocks the week
            print(f"  hashtag boost skipped: {e}")
        material.mark([p for p in posts if p["status"] == "drafted"])
    posts += [{**s, "status": "needs_human", "guard": {"errors": [why], "warnings": []}} for s, why in held]
    return posts + (own if street else []), result.get("scripts", {})
