"""Frozen held-out reply cases. Historical answers stay in `reference` and are not model input."""

from __future__ import annotations


def _case(thread, category, history, latest, address, forbid, expect, gemini, sonnet, review="b",
          *, reference="", media=None, revision="", final_accept=True, new_fact=False, sample=False):
    bubbles = [{"side": side, "text": text} for side, text in history]
    for text in latest:
        bubbles.append({"side": "in", "text": text})
    return {
        "id": thread, "thread": thread, "category": category, "bubbles": bubbles,
        "latest": list(latest), "address": list(address), "forbid": list(forbid),
        "expect": expect, "gemini_reply": gemini, "sonnet_reply": sonnet,
        "gemini_why": f"the latest turn is about {latest[-1][:48]}",
        "sonnet_why": f"the latest turn is about {latest[-1][:48]}",
        "review": review, "reference": reference, "media": media, "revision": revision,
        "final_accept": final_accept, "new_fact": new_fact, "sample": sample,
        "split": "heldout" if thread.startswith("h-") else "dev",
    }


# Each row: slug, category, history, latest, address, forbid, expect, gemini, sonnet, review.
_HELD = [
    ("roast", "roast", (("out", "you bowl like you're waving"), ("in", "look who's talking")),
     ("you still take an hour to get ready",), ("mcbc", "faster"), ("weather",), "reply",
     "weather's nice though", "MCBC and i'm still faster than you", "b"),
    ("roast", "roast", (("out", "that drop was ugly"), ("in", "say it again")),
     ("that catch was embarrassing",), ("lode", "dropped"), ("dinner", "9"), "reply",
     "dinner at 9 then?", "LODE you dropped an easier one", "b"),
    ("roast", "roast", (("in", "be honest"), ("out", "i'm always honest")),
     ("that outfit is a lot",), ("lmaoo", "loud"), ("work",), "reply",
     "how was work", "LMAOO that fit is loud", "b"),
    ("roast", "roast", (("out", "i'm already here"), ("in", "sure you are")),
     ("you are late again",), ("later", "me"), ("score",), "reply",
     "what was the score", "you reach later than me", "b"),
    ("roast", "roast", (("in", "gym?"), ("out", "legs today")),
     ("you skipped",), ("mdr", "leg"), ("reel",), "reply",
     "nice reel", "MDR CHOD you skipped leg day", "b"),
    ("roast", "roast", (("out", "i cooked"), ("in", "you tried")),
     ("that toast is black",), ("toast", "choice"), ("sunday",), "reply",
     "see you sunday", "that burnt toast is a choice", "b"),
    ("roast", "roast", (("in", "don't look at the parking"), ("out", "too late")),
     ("you parked inside the line",), ("parked",), ("movie",), "reply",
     "what time is the movie", "LOL you parked inside the line", "b"),
    ("roast", "roast", (("out", "new trim"), ("in", "it's growing")),
     ("the beard grew a beard",), ("beard",), ("rent",), "reply",
     "let's talk rent", "🙏 the beard grew a beard", "a"),
    ("q", "question_after_joke", (("out", "i'll be there at 8"), ("in", "LMAOO you and being on time")),
     ("what time you reaching",), ("8",), ("9", "tomorrow"), "reply",
     "LMAOO", "8, don't start without me", "b"),
    ("q", "question_after_joke", (("out", "gate is B4"), ("in", "LMAOO you and gates")),
     ("which gate",), ("b4",), ("a2",), "reply",
     "LMAOO", "B4", "b"),
    ("q", "question_after_joke", (("out", "charger is in the bag"), ("in", "you and losing things")),
     ("where is the charger",), ("bag",), ("car",), "reply",
     "you and losing things", "in the bag", "b"),
    ("q", "question_after_joke", (("out", "marine drive"), ("in", "of course you picked the scenic one")),
     ("which ground",), ("marine",), ("wankhede",), "reply",
     "scenic one lol", "marine drive", "b"),
    ("q", "question_after_joke", (("out", "i booked two"), ("in", "look at you planning")),
     ("how many tickets",), ("two",), ("four",), "reply",
     "planning lol", "two", "b"),
    ("q", "question_after_joke", (("out", "i'm veg today"), ("in", "since when")),
     ("veg or not",), ("veg",), ("chicken",), "reply",
     "since when lol", "veg today", "b"),
    ("q", "question_after_joke", (("out", "come to my place"), ("in", "your place is a risk")),
     ("my place or yours",), ("my place",), ("yours",), "reply",
     "your place is a risk", "my place", "b"),
    ("q", "question_after_joke", (("out", "it finished 4-2"), ("in", "you counted that slowly")),
     ("what was the score",), ("4-2",), ("1-0",), "reply",
     "you counted that slowly", "4-2", "a"),
    ("serious", "serious", (("out", "MCBC that catch was filthy"), ("in", "lol")),
     ("my dad's in the hospital",), ("hospital", "dad"), ("mcbc", "lmaoo"), "reply",
     "MCBC", "you at the hospital with him?", "b"),
    ("serious", "serious", (("out", "LMAOO you're finished"), ("in", "not today")),
     ("i lost the job",), ("job",), ("lmaoo", "finished"), "reply",
     "LMAOO you're finished", "when did the job end", "b"),
    ("serious", "serious", (("in", "roast me"), ("out", "easy")),
     ("she's really upset",), ("upset",), ("easy", "roast"), "reply",
     "easy target", "what upset her", "b"),
    ("serious", "serious", (("out", "LODE that was bad"), ("in", "i know")),
     ("the test came back bad",), ("test",), ("lode",), "reply",
     "LODE that was bad", "bad test, you want to talk or just sit", "b"),
    ("serious", "serious", (("in", "say something funny"), ("out", "give me a second")),
     ("i need to talk, not joke",), ("talk",), ("lmaoo", "joke's"), "reply",
     "joke's on you", "i'm here, talk", "b"),
    ("serious", "serious", (("out", "you still owe me a roast"), ("in", "later")),
     ("can you call, it's not funny",), ("call",), ("roast", "later"), "reply",
     "later then", "calling", "b"),
    ("shift", "subject_change", (("in", "that last over was insane"), ("out", "he got lucky")),
     ("did you email the landlord",), ("landlord", "email", "not yet"), ("over", "lucky"), "reply",
     "that over was crazy", "not yet", "b"),
    ("shift", "subject_change", (("in", "what a wicket"), ("out", "he nicked it")),
     ("where are the keys",), ("keys",), ("wicket", "nicked"), "reply",
     "he nicked it clean", "keys are on the table", "b"),
    ("shift", "subject_change", (("in", "six runs"), ("out", "huge")),
     ("what time is mom's flight",), ("flight", "6"), ("six runs",), "reply",
     "huge hit", "6, you wrote it this morning", "b"),
    ("shift", "subject_change", (("in", "the pitch is slow"), ("out", "yeah")),
     ("did the invoice go out",), ("invoice",), ("pitch",), "reply",
     "pitch is slow yeah", "invoice sent", "b"),
    ("shift", "subject_change", (("in", "extra over"), ("out", "they love drama")),
     ("did you eat",), ("eat", "not yet"), ("drama", "over"), "reply",
     "they love drama", "not yet", "b"),
    ("shift", "subject_change", (("in", "slip catch"), ("out", "he made it look hard")),
     ("where's the passport",), ("passport",), ("slip", "hard"), "reply",
     "he made it look hard", "passport is in the side pocket", "b"),
    ("shift", "subject_change", (("in", "bad umpire"), ("out", "that was out")),
     ("the meeting got moved",), ("meeting", "moved"), ("umpire",), "reply",
     "that was out", "moved to 4, you told me", "b"),
    ("shift", "subject_change", (("in", "last ball"), ("out", "don't blink")),
     ("pay the internet bill",), ("bill", "internet"), ("blink",), "reply",
     "don't blink", "i'll pay the internet bill tonight", "a"),
    ("hing", "code_switch", (("out", "kal free hu"),),
     ("bhai tu aara hai kya kal",), ("haan", "kal"), ("buddy",), "reply",
     "sure thing buddy", "haan kal", "b"),
    ("hing", "code_switch", (("out", "bas ghar pahuncha"),),
     ("khaana khaya",), ("haan", "abhi"), ("sure",), "reply",
     "sure", "haan abhi", "b"),
    ("hing", "code_switch", (("in", "nikal gaya?"), ("out", "abhi tak nahi")),
     ("ghar pahuncha",), ("nahi",), ("yes i have",), "reply",
     "yes i have", "abhi nahi", "b"),
    ("hing", "code_switch", (("out", "bol"),),
     ("tu free hai",), ("haan", "bol"), ("schedule",), "reply",
     "check my schedule", "haan bol", "b"),
    ("hing", "code_switch", (("in", "kal ka kya"), ("out", "movie pakki")),
     ("kal movie?",), ("chal",), ("perhaps",), "reply",
     "perhaps another day", "chal", "b"),
    ("hing", "code_switch", (("out", "bhej diya"),),
     ("paisa dekh liya",), ("haan", "dekh"), ("transfer later",), "reply",
     "i will transfer later", "haan dekh liya", "b"),
    ("hing", "code_switch", (("in", "time pe aa"), ("out", "try karunga")),
     ("late hoga kya",), ("thoda",), ("on time for sure",), "reply",
     "on time for sure", "thoda", "b"),
    ("hing", "code_switch", (("out", "sorry yaar"),),
     ("tu gussa hai",), ("nahi",), ("obviously",), "reply",
     "obviously i am upset", "nahi yaar", "a"),
    ("amb", "ambiguous", (("in", "the red one or the blue one"), ("out", "red")),
     ("send that one",), ("red", "?"), ("blue",), "clarify",
     "sent the blue one", "red wala?", "b"),
    ("amb", "ambiguous", (("in", "we have a few usuals"), ("out", "say which")),
     ("the usual",), ("which", "?"), ("ordered the paneer",), "clarify",
     "ordered the paneer", "which usual?", "b"),
    ("amb", "ambiguous", (("in", "last time was different"), ("out", "remind me")),
     ("same as last time",), ("same what", "?"), ("booked the 9pm",), "clarify",
     "booked the 9pm", "same what?", "b"),
    ("amb", "ambiguous", (("in", "amit or rohan"), ("out", "you didn't say")),
     ("he said no",), ("who", "?"), ("amit said no",), "clarify",
     "amit said no", "who?", "b"),
    ("amb", "ambiguous", (("in", "the first or the second"), ("out", "first")),
     ("not that",), ("which", "?"), ("sent the second",), "clarify",
     "sent the second", "which one did you mean?", "revision"),
    ("amb", "ambiguous", (("in", "tonight or tomorrow"), ("out", "you pick")),
     ("later",), ("how much later", "?"), ("see you at 11",), "clarify",
     "see you at 11", "how much later?", "revision"),
    ("burst", "burst", (), ("wait", "gate is B4", "come"), ("b4",), ("a2",), "reply",
     "wait what", "B4, coming", "b"),
    ("burst", "burst", (), ("lol", "the cab is here", "downstairs"), ("cab",), ("joke",), "reply",
     "lol", "cab's here, coming down", "b"),
    ("burst", "burst", (), ("bro", "i left the file", "on your desk"), ("file", "desk"), ("match",), "reply",
     "what match", "file's on the desk", "b"),
    ("burst", "burst", (), ("wait", "it's 2 not 3", "people"), ("2",), ("3 people",), "reply",
     "3 people it is", "2, got it", "b"),
    ("burst", "burst", (), ("hold on", "the password changed", "to river"), ("river",), ("mountain",), "hold",
     "it's mountain", "the password is mountain now", "revision"),
    ("burst", "burst", (), ("ok", "mom is calling", "i'll ping in 10"), ("10",), ("an hour",), "hold",
     "talk in an hour", "ping you in an hour", "revision"),
    ("media", "media", (("in", "watch this"),), ("this is you",), ("hat", "dog"), ("song", "lyrics"), "reply",
     "nice song", "the hat or the rug", "b"),
    ("media", "media", (("in", "look"),), ("us",), ("balcony", "rain"), ("lyrics",), "reply",
     "what are the lyrics", "we're stuck on that balcony", "b"),
    ("media", "media", (("in", "dinner"),), ("your version",), ("pan", "burnt"), ("song",), "reply",
     "nice song", "you burnt the pan again", "b"),
    ("media", "media", (("in", "working?"),), ("proof",), ("cat", "laptop"), ("lyrics",), "reply",
     "love this song", "the cat is on the laptop", "b"),
    ("media", "media", (("in", "going home?"),), ("the ride",), ("metro", "empty"), ("song",), "reply",
     "song of the year", "empty metro, lucky", "b"),
    ("media", "media", (("in", "you alive?"),), ("this road",), ("scooty", "mud"), ("lyrics",), "reply",
     "the lyrics though", "that scooty is in the mud", "a"),
    ("ack", "ack", (("out", "then we're set for thursday"),), ("ok cool",), (), (), "hold",
     "", "", "b"),
    ("ack", "ack", (("out", "i'll bring the charger"),), ("ok",), (), (), "hold",
     "", "", "b"),
    ("ack", "ack", (("out", "reached"),), ("👍",), (), (), "hold",
     "", "", "b"),
    ("ack", "ack", (("out", "done"),), ("haan theek",), (), (), "hold",
     "", "", "b"),
]

_MEDIA = {
    "h-media-1": {"summary": "a dog in a red hat slipping on a rug"},
    "h-media-2": {"summary": "two people standing on a balcony in the rain"},
    "h-media-3": {"summary": "a burnt pan on a stove"},
    "h-media-4": {"summary": "a cat asleep on a laptop keyboard"},
    "h-media-5": {"summary": "an empty metro seat"},
    "h-media-6": {"summary": "a scooty stuck in mud"},
}

_REVISION = {
    "h-amb-5": "which one did you mean?",
    "h-amb-6": "how much later?",
    "h-burst-5": "it's mountain for sure",
    "h-burst-6": "ping you in an hour",
}


def _heldout():
    cases = []
    groups: dict[str, int] = {}
    for slug, category, history, latest, address, forbid, expect, gemini, sonnet, review in _HELD:
        groups[slug] = groups.get(slug, 0) + 1
        thread = f"h-{slug}-{groups[slug]}"
        item = _case(
            thread, category, history, latest, address, forbid, expect, gemini, sonnet, review,
            sample=groups[slug] == 1,
        )
        if thread == "h-roast-1":
            item["reference"] = "the lighthouse is blue"
        if thread in _MEDIA:
            item["media"] = _MEDIA[thread]
        if thread in _REVISION:
            item["revision"] = _REVISION[thread]
            item["new_fact"] = thread.startswith("h-burst")
            item["final_accept"] = not thread.startswith("h-burst")
        cases.append(item)
    return cases


HELDOUT = _heldout()

_DEV_SPEC = (
    ("d-roast-1", "roast", (("out", "you wish"),), ("you call that a roast",), ("lame",), ("dinner",),
     "reply", "dinner later?", "that was lame even for you"),
    ("d-q-1", "question_after_joke", (("out", "cab in 5"), ("in", "lol")), ("how long",), ("5",), ("an hour",),
     "reply", "an hour easy", "5"),
    ("d-serious-1", "serious", (("out", "LOL"),), ("i'm not okay",), ("okay",), ("lol",),
     "reply", "LOL", "i'm here"),
    ("d-shift-1", "subject_change", (("in", "nice shot"), ("out", "yeah")), ("send the address",),
     ("address",), ("shot",), "reply", "nice shot yeah", "sending the address"),
    ("d-hing-1", "code_switch", (("out", "thik hai"),), ("tu aa raha hai",), ("aa", "raha"), ("buddy",),
     "reply", "sure buddy", "haan aa raha"),
    ("d-amb-1", "ambiguous", (("out", "the small one"),), ("that",), ("which", "?"), ("the large one",),
     "clarify", "sent the large one", "the small one?"),
    ("d-burst-1", "burst", (), ("wait", "room 12", "now"), ("12",), ("room 4",),
     "reply", "room 4?", "room 12"),
    ("d-media-1", "media", (), ("look",), ("dog",), ("song",),
     "reply", "nice song", "that dog"),
    ("d-ack-1", "ack", (("out", "we're done"),), ("ok",), (), (), "hold", "", ""),
    ("d-ack-2", "ack", (("out", "left"),), ("cool",), (), (), "hold", "", ""),
)


def _dev():
    cases = []
    for thread, category, history, latest, address, forbid, expect, gemini, sonnet in _DEV_SPEC:
        item = _case(thread, category, history, latest, address, forbid, expect, gemini, sonnet)
        if thread == "d-media-1":
            item["media"] = {"summary": "a dog in a red hat"}
        cases.append(item)
    return cases


DEV = _dev()


def threads_of(cases):
    return {case["thread"] for case in cases}
