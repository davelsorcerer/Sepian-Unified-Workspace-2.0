"""Spelling turns must not move mood or trust.

The model is distilbert: letters spelled out one by one look like noise
to the uncased tokenizer, and the head answers with a confident negative
label. analyze() must short-circuit before the model is loaded, return
the neutral vectors, and say why, so both callers leave mood and the
affinity record alone.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from emotion_classifier import EmotionClassifier, NEUTRAL_VECTORS


def check(ok, label, detail=""):
    print(("  PASS  " if ok else "  FAIL  ") + label +
          (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        raise SystemExit(1)


print("Mood classifier: spelling is not an emotion")

clf = EmotionClassifier()
check("love" in clf.emotion_map,
      "the model's love label is mapped", sorted(clf.emotion_map))

spelling = [
    "how do you spell klugin",
    "spell it k-l-u-g-i-n",
    "well it is spelled klugin in parentheses",
    "k.l.u.g.i.n",
    "i n s l a s h i n",
]
for text in spelling:
    check(EmotionClassifier.is_spelling(text),
          f"spelling is recognised: {text!r}")

normal = [
    "I am so happy to see you today!",
    "This is frustrating and I hate it.",
    "I wonder why the stars look like that tonight.",
]
for text in normal:
    check(not EmotionClassifier.is_spelling(text),
          f"normal speech is not spelling: {text!r}")

clf = EmotionClassifier()
for text in spelling:
    vectors = clf.analyze(text)
    check(clf.last_skip_reason == "spelling",
          f"analyze skips the model: {text!r}", clf.last_skip_reason)
    check(vectors == NEUTRAL_VECTORS,
          "skipped turn returns the neutral vectors", vectors)
    check(clf.classifier is None,
          "skipping does not load distilbert")

print("\nALL PASS")
