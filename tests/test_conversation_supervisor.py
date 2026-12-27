#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_conversation_supervisor.py -- every turn is mapped; only an addressed
ambient turn is answered.

Run:  ./venv/bin/python tests/test_conversation_supervisor.py
No Tk, no model, no network: the model and clock are injected.
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from supervisor import (CONVERSATION_SYSTEM_PROMPT,
                        MAX_CONVERSATION_CONTEXT_CHARS,
                        MAX_CONVERSATION_TURNS,
                        MAX_SIDE_CONVERSATIONS, Supervisor)

FAILURES = []


def check(ok, label, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}"
          + (f" :: {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(label)


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


class Recorder:
    def __init__(self, reply):
        self.reply = reply
        self.calls = 0
        self.prompts = []

    def __call__(self, prompt):
        self.calls += 1
        self.prompts.append(prompt)
        return self.reply


def make(reply, cfg=None, side_conversations=None):
    clock = Clock()
    llm = Recorder(reply)
    sup = Supervisor(
        cfg=dict({"supervisor_enabled": True}, **(cfg or {})),
        llm=llm,
        clock=clock,
        side_conversations_provider=(
            (lambda: side_conversations)
            if side_conversations is not None else None),
        rng=type("Rng", (), {"random": lambda self: 0.0})(),
    )
    return sup, llm, clock


def decision(respond=True, clue="Answer the request.", topic="testing",
             likelihood=None):
    data = {
        "respond": respond,
        "addressed_to": "Adam" if respond else "David",
        "topic": topic,
        "clue": clue,
        "reason": "test",
    }
    if likelihood is not None:
        data["likelihood"] = likelihood
    return json.dumps(data)


print("Conversation map: direct turns are mapped without a model call")

sup, llm, _ = make(decision())
d = sup.observe_turn("What time is it?", speaker="David",
                     source="typed", direct=True)
check(d["respond"] is True, "direct turn is answered", d)
check(llm.calls == 0, "direct turn does not call the model", llm.calls)
context = sup.conversation_context(d)
check("CONVERSATION MAP" in context, "map is attached to the request", context)
check("What time is it?" in context, "the direct turn is in the map", context)
check("CURRENT TURN DECISION" in context, "the current turn is explicit", context)

print("Conversation map: retained side conversations are mapped")

side_entries = [
    {"ts": "2026-11-11T10:00:00Z", "speaker": "Alex",
     "source": "voice-ambient", "text": "Did you book the table?",
     "decision": {"respond": False, "topic": "lunch",
                  "likelihood": 0.22,
                  "clue": "They are talking to each other."}},
    {"ts": "2026-11-11T10:01:00Z", "speaker": "David",
     "source": "voice-ambient", "text": "Not yet; after work.",
     "decision": {"respond": False, "topic": "lunch",
                  "likelihood": 0.18,
                  "clue": "A side conversation about dinner."}},
]
sup, llm, _ = make(decision(), side_conversations=side_entries)
standalone = sup.conversation_context()
check("SIDE CONVERSATIONS" in standalone
      and "Did you book the table?" in standalone,
      "side context stands on its own before the live map starts",
      standalone)
direct = sup.observe_turn("Hello.", speaker="David",
                          source="typed", direct=True)
context = sup.conversation_context(direct)
check("SIDE CONVERSATIONS" in context
      and "Did you book the table?" in context,
      "the side map is attached to the request context", context)
check("lunch" in context and "They are talking to each other." in context,
      "side topics and clues are preserved", context)
dossier = sup.dossier(0)
check(dossier.get("side_conversations", [])[0].get("topic") == "lunch",
      "the supervisor dossier carries the side map", dossier)
check(dossier["side_conversations"][0].get("likelihood") == 0.22,
      "the reply likelihood is preserved", dossier)
prompt = sup.build_conversation_prompt(
    {"speaker": "David", "source": "voice-ambient", "text": "What time?"})
check('"side_conversations"' in prompt
      and "Did you book the table?" in prompt,
      "the addressee decision sees the side map", prompt)

many = [{"speaker": "Alex", "text": f"side conversation {i}"}
        for i in range(MAX_SIDE_CONVERSATIONS + 5)]
sup, _, _ = make(decision(), side_conversations=many)
bounded = sup._side_conversations()
check(len(bounded) == MAX_SIDE_CONVERSATIONS,
      "the side map is bounded", len(bounded))
check("side conversation 0" not in
      [entry.get("text") for entry in bounded],
      "the oldest side turn falls out", bounded)

sup, _, _ = make(decision(),
                 cfg={"supervisor_side_conversations_enabled": False},
                 side_conversations=side_entries)
check(sup.dossier(0).get("side_conversations") is None,
      "side context can be disabled", sup.dossier(0))

print("Conversation map: a side conversation stays silent")

sup, llm, _ = make(decision(False, "They are talking to each other.",
                            "lunch"))
d = sup.observe_turn("Did you book the table?", speaker="Alex",
                     source="voice-ambient", direct=False)
check(d["respond"] is False, "ambient side conversation is not answered", d)
check(llm.calls == 1, "ambient turn is judged by the model", llm.calls)
check("lunch" in d["topic"], "the topic is carried", d)
check("Do not answer" in sup.conversation_context(d),
      "the request context tells Adam to stay quiet")

print("Conversation map: an addressed ambient turn is answered")

sup, llm, _ = make(decision(True, "David used Adam's name."))
d = sup.observe_turn("Adam, can you hear me?", speaker="David",
                     source="voice-ambient", direct=False)
check(d["respond"] is True and d["addressed_to"] == "Adam",
      "addressed ambient turn is answered", d)
check(llm.calls == 0,
      "an explicit leading name does not need a model judgement", llm.calls)

print("Conversation map: the model sees the words before and the latest turn")

sup, llm, _ = make(decision(True, "Adam was asked.", "time",
                            likelihood=0.84))
sup.observe_turn("Adam, what time is it?", speaker="David",
                 source="typed", direct=True)
d = sup.observe_turn("Seven o'clock.", speaker="David",
                     source="voice-ambient", direct=False)
prompt = llm.prompts[-1]
check("Adam, what time is it?" in prompt and "Seven o'clock." in prompt,
      "prior words and the latest words are both in the prompt", prompt)
check('"latest_turn"' in prompt, "the latest turn is marked explicitly",
      prompt)

print("Conversation map: the contextual probability decides the gate")

sup, llm, _ = make(decision(False, "Context points to Adam.", "time",
                            likelihood=0.82))
d = sup.observe_turn("What time is it?", speaker="David",
                     source="voice-ambient", direct=False)
check(d["respond"] is True and d["likelihood"] == 0.82,
      "a high contextual probability wins over a false bool", d)

sup, llm, _ = make(decision(True, "They are talking to each other.",
                            "lunch", likelihood=0.18))
d = sup.observe_turn("Did you book the table?", speaker="Alex",
                     source="voice-ambient", direct=False)
check(d["respond"] is False,
      "a low contextual probability wins over a true bool", d)

print("Conversation map: a leading name cannot be dismissed")

for text in ("Adam, I haven't decided yet.",
             "Hey Adam, I didn't say that.",
             "Adam, I didn't see that.",
             "Adam can you hear me?",
             "Adam turn on the lights."):
    sup, llm, _ = make(decision(False, "They are talking to each other.",
                                "dinner", likelihood=0.05))
    d = sup.observe_turn(text, speaker="David",
                         source="voice-ambient", direct=False)
    check(d["respond"] is True and d["likelihood"] >= 0.85,
          f"leading name overrides a low model score: {text}", d)
    check(d["reason"] == "leading direct address",
          f"the leading-address override is recorded: {text}", d)

sup, llm, _ = make(decision(False, "They are talking about Adam.",
                            "Adam", likelihood=0.05))
d = sup.observe_turn("Adam is the one who said that.", speaker="David",
                     source="voice-ambient", direct=False)
check(d["respond"] is False,
      "a third-person mention is still not direct address", d)

sup, llm, _ = make(decision(False, "They are talking about Adam.",
                            "Adam", likelihood=0.05))
d = sup.observe_turn("I told Adam already.", speaker="David",
                     source="voice-ambient", direct=False)
check(d["respond"] is False,
      "a mid-sentence mention is still not direct address", d)

print("Conversation map: Adam at the end or after a full stop is direct")

for text in ("I did not see you bow, Adam.",
             "Please check the camera, Adam",
             "He sent it to Carol. Adam, we're at Eva's."):
    sup, llm, _ = make(decision(False, "They are talking.", "lunch",
                                likelihood=0.05))
    d = sup.observe_turn(text, speaker="David",
                         source="voice-ambient", direct=False)
    check(d["respond"] is True and llm.calls == 0,
          f"a vocative is decided locally: {text}", d)

for text in ("I asked Adam.", "I told Adam already.",
             "Adam is the one who said that."):
    sup, llm, _ = make(decision(False, "They are talking.", "lunch",
                                likelihood=0.05))
    d = sup.observe_turn(text, speaker="David",
                         source="voice-ambient", direct=False)
    check(d["respond"] is False,
          f"a mention stays with the model: {text}", d)

print("Conversation map: long context keeps the newest turns")

big_side = [{"ts": f"2026-11-11T10:{i:02d}:00Z", "speaker": "Alex",
             "source": "voice-ambient",
             "text": f"side conversation number {i} " + ("x" * 180),
             "decision": {"respond": False, "topic": "chat",
                          "clue": "another room"}}
            for i in range(MAX_SIDE_CONVERSATIONS)]
sup, llm, _ = make(decision(), side_conversations=big_side)
for i in range(MAX_CONVERSATION_TURNS):
    sup.observe_turn(f"room turn {i} " + ("y" * 300), speaker="David",
                     source="typed", direct=True)
direct = sup.observe_turn("Adam, the newest request.", speaker="David",
                          source="typed", direct=True)
context = sup.conversation_context(direct)
check("the newest request" in context,
      "the newest room turn is never cut from the context", context[-300:])
check(len(context) <= MAX_CONVERSATION_CONTEXT_CHARS,
      "the context stays inside its limit", len(context))
check("side conversation number 0 " not in context,
      "the oldest side talk is dropped first", context[:500])
check(any(line.startswith("- ") and "to " in line
          for line in context.splitlines()),
      "kept transcript lines stay whole", context[-300:])

print("Conversation map: a marginal follow-up now clears the looser gate")

sup, llm, _ = make(decision(True, "It follows Adam's last turn.", "plans",
                            likelihood=0.47))
check(sup.conversation_threshold == 0.45,
      "the default gate is 0.45", sup.conversation_threshold)
d = sup.observe_turn("Do you need the notes for that?", speaker="David",
                     source="voice-ambient", direct=False)
check(d["respond"] is True,
      "a marginal follow-up is answered", d)

sup, llm, _ = make(decision(False, "They are talking to each other.",
                            "lunch", likelihood=0.32))
d = sup.observe_turn("Did you book the table?", speaker="Alex",
                     source="voice-ambient", direct=False)
check(d["respond"] is False,
      "clear side talk still stays quiet", d)

sup, llm, _ = make(decision(True, "Probably Adam.", "time",
                            likelihood=0.62),
                   cfg={"supervisor_conversation_threshold": 0.7})
d = sup.observe_turn("What time is it?", speaker="David",
                     source="voice-ambient", direct=False)
check(d["respond"] is False, "a configured threshold is applied", d)

print("Conversation map: the conversation system prompt is used")

sup, llm, _ = make(decision())
sup.llm = None
seen = []

def fake_call(system, prompt, timeout=None):
    seen.append((system, prompt))
    return decision(True, "It is addressed to Adam.", "time",
                    likelihood=0.8)

sup._call_llm = fake_call
d = sup.observe_turn("What time is it?", speaker="David",
                     source="voice-ambient", direct=False)
check(seen and seen[0][0] == CONVERSATION_SYSTEM_PROMPT,
      "the addressee system prompt reaches the model",
      seen[0][0][:80] if seen else "")
check(seen and "CONVERSATION MAP" in seen[0][1],
      "the map is the user message", seen[0][1][:100] if seen else "")
check("name is optional" in CONVERSATION_SYSTEM_PROMPT.lower(),
      "the prompt does not require the wake name")

print("Conversation map: a nameless request can reach Adam without the model")

sup, llm, _ = make("not json")
d = sup.observe_turn("Can you turn the lights off?", speaker="David",
                     source="voice-ambient", direct=False)
check(d["respond"] is True
      and d["reason"] == "local relevance fallback",
      "a nameless assistant request is answered when judgement fails", d)

sup, llm, _ = make("not json")
d = sup.observe_turn("What's the weather like?", speaker="David",
                     source="voice-ambient", direct=False)
check(d["respond"] is True,
      "a nameless question for the assistant is answered", d)

sup, llm, _ = make("not json")
sup.record_reply("What time should we leave?")
d = sup.observe_turn("Seven o'clock.", speaker="David",
                     source="voice-ambient", direct=False)
check(d["respond"] is True,
      "a short follow-up after Adam is answered without his name", d)

sup, llm, _ = make("not json")
d = sup.observe_turn("We should leave at six.", speaker="Alex",
                     source="voice-ambient", direct=False)
check(d["respond"] is False,
      "ordinary side talk still stays quiet when judgement fails", d)

sup, llm, _ = make(decision(False, "They are talking to each other.",
                            "lunch"))
sup.observe_turn("Did you book the table?", speaker="Alex",
                 source="voice-ambient", direct=False)
sup.observe_turn("Not yet; after work.", speaker="David",
                 source="voice-ambient", direct=False)
llm.reply = "not json"
d = sup.observe_turn("Did you get the tickets?", speaker="Alex",
                     source="voice-ambient", direct=False)
check(d["respond"] is False,
      "two-speaker side talk stays quiet without the model", d)

print("Conversation map: malformed judgement fails safe")

sup, llm, _ = make("Sure, I think he should answer.")
d = sup.observe_turn("We should leave at six.", speaker="Alex",
                     source="voice-ambient", direct=False)
check(d["respond"] is False, "unparseable side talk stays silent", d)
check("name fallback" not in d["reason"], "no invented address", d)

sup, llm, _ = make("not json")
d = sup.observe_turn("I asked Adam to check it.", speaker="David",
                     source="voice-ambient", direct=False)
check(d["respond"] is True, "a named Adam still gets through", d)
check("name fallback" in d["reason"], "the fallback is recorded", d)

print("Conversation map: parsing and limits")

fenced = "```json\n" + decision(False, "Not for Adam.") + "\n```"
parsed = Supervisor.parse_conversation_reply(fenced)
check(parsed is not None and parsed["respond"] is False,
      "a fenced JSON decision is accepted", parsed)
parsed = Supervisor.parse_conversation_reply(
    decision(False, likelihood=0.81))
check(parsed is not None and parsed["likelihood"] == 0.81,
      "the contextual likelihood is parsed", parsed)
check(Supervisor.parse_conversation_reply('{"clue": "no respond key"}')
      is None, "a missing respond key is rejected")
check(Supervisor.parse_conversation_reply("") is None,
      "an empty reply is rejected")

sup, llm, _ = make(decision())
for i in range(MAX_CONVERSATION_TURNS + 5):
    sup.observe_turn(f"direct turn {i}", speaker="David",
                     source="typed", direct=True)
check(len(sup._conversation) == MAX_CONVERSATION_TURNS,
      "the map keeps only the rolling window", len(sup._conversation))
check("direct turn 0" not in sup.conversation_context(),
      "the oldest turn falls out", sup.conversation_context())

sup.record_reply("I can hear you.")
check(any(e.get("source") == "reply" and e.get("speaker") == "Adam"
          for e in sup._conversation), "Adam's reply is in the map",
      sup._conversation)
check("Adam" in sup.conversation_context(), "the reply is visible in context")

print("Conversation map: disabled gating preserves the old behaviour")

sup, llm, _ = make(decision(False),
                   cfg={"supervisor_conversation_enabled": False})
d = sup.observe_turn("This is ambient.", speaker="Alex",
                     source="voice-ambient", direct=False)
check(d["respond"] is True, "disabled gating does not silence Adam", d)
check(llm.calls == 0, "disabled gating makes no model call", llm.calls)

sup, llm, _ = make(decision())
sup.observe_turn("hello", speaker="David", source="typed", direct=True)
check("conversation map:" in sup.snapshot(), "the snapshot shows the map",
      sup.snapshot())

print()
if FAILURES:
    print(f"{len(FAILURES)} FAILURE(S):")
    for failure in FAILURES:
        print("  -", failure)
    sys.exit(1)
print("ALL PASS")
