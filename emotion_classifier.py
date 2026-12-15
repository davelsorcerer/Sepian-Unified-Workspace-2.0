"""Text mood classifier.

The model is a distilbert emotion head. It is sensitive to *surface*
form: letters spelled out one by one ("k-l-u-g-i-n", "i-n slash i-n")
or a turn that is mostly single letters reads as noise to the uncased
tokenizer, and the head answers with a confident negative label. That
label used to move valence and, through BoundaryLayer.record_interaction,
the speaker's trust score. Spelling is not an emotion, so a spelling turn
is skipped instead of scored: analyze() returns the neutral vectors and
sets last_skip_reason, and the callers leave mood and trust alone.
"""

import re

from transformers import pipeline
import numpy as np

NEUTRAL_VECTORS = {
    "stability": 0.5,
    "valence": 0.5,
    "arousal": 0.5,
    "curiosity": 0.5,
    "trust": 0.5,
    "love": 0.5,
}

# "How do you spell ...", "spell it", "it is spelled ...": the turn is
# about letters, not feelings.
_SPELL_CUE = re.compile(
    r"\b(?:how\s+do\s+you\s+spell|spell\s+it|spell\s+that|spell\s+this|"
    r"spell\s+the\s+word|spell(?:ed|ing|s)?|spell-?check|letter\s+by\s+letter)\b",
    re.I,
)

# Letters separated by hyphens, dots, slashes or spaces:
# "k-l-u-g-i-n", "k.l.u.g.i.n", "i/n", "i n s l a s h".
_LETTER_RUN = re.compile(r"\b(?:[a-z][\s.\-/\\]+){2,}[a-z]\b", re.I)


class EmotionClassifier:
    def __init__(self):
        self.classifier = None
        # "spelling" when the last analyze() call was skipped, else None.
        self.last_skip_reason = None

        # Mapping GoEmotions/Standard labels to our mood vectors
        # Format: {label: {vector: impact_value}}
        self.emotion_map = {
            "joy": {"valence": 0.8, "arousal": 0.6, "stability": 0.7, "trust": 0.6, "curiosity": 0.3, "love": 0.6},
            "love": {"valence": 0.9, "arousal": 0.5, "stability": 0.8, "trust": 0.9, "curiosity": 0.3, "love": 0.95},
            "anger": {"valence": 0.1, "arousal": 0.9, "stability": 0.2, "trust": 0.1, "curiosity": 0.1, "love": 0.05},
            "fear": {"valence": 0.2, "arousal": 0.8, "stability": 0.1, "trust": 0.2, "curiosity": 0.2, "love": 0.2},
            "sadness": {"valence": 0.2, "arousal": 0.2, "stability": 0.4, "trust": 0.4, "curiosity": 0.1, "love": 0.25},
            "surprise": {"valence": 0.6, "arousal": 0.7, "stability": 0.5, "trust": 0.5, "curiosity": 0.9, "love": 0.5},
        }

    @staticmethod
    def is_spelling(text):
        """True when the turn is spelling rather than feeling.

        Deliberately runs before the model, so a spelling turn never
        loads or queries distilbert and can never dent trust.
        """
        text = str(text or "").strip()
        if not text:
            return False
        if _SPELL_CUE.search(text):
            return True
        if _LETTER_RUN.search(text):
            return True
        # Mostly single-letter words ("i n s l a s h i n").
        words = re.findall(r"[A-Za-z]+", text)
        if len(words) >= 4:
            singles = sum(1 for word in words if len(word) == 1)
            if singles / len(words) >= 0.5:
                return True
        return False

    def analyze(self, text):
        """
        Analyzes text and returns a dictionary of the mood vectors.

        A spelling turn returns the neutral vectors and sets
        ``last_skip_reason = "spelling"``; callers must not feed that
        result to the mood engine or the affinity map.
        """
        self.last_skip_reason = None
        if self.is_spelling(text):
            self.last_skip_reason = "spelling"
            return dict(NEUTRAL_VECTORS)

        if self.classifier is None:
            # Lazy load the model only when first needed
            self.classifier = pipeline("text-classification", model="bhadresh-savani/distilbert-base-uncased-emotion", top_k=None)

        results = self.classifier(text)[0]

        # Initialize vectors at neutral (0.5)
        vectors = dict(NEUTRAL_VECTORS)

        # We weight the vectors based on the confidence scores of the detected emotions
        total_weight = 0
        for res in results:
            label = res['label']
            score = res['score']

            if label in self.emotion_map:
                impacts = self.emotion_map[label]
                for vector, value in impacts.items():
                    vectors[vector] += (value - 0.5) * score
                total_weight += score

        # Clamp values between 0 and 1
        return {k: max(0.0, min(1.0, v)) for k, v in vectors.items()}


if __name__ == "__main__":
    clf = EmotionClassifier()
    test_texts = [
        "I am so excited to see what happens next!",
        "This is absolutely frustrating and I hate it.",
        "I wonder why the stars look like that tonight.",
        "I love you, Adam.",
    ]
    for t in test_texts:
        print(f"Text: {t} \nResult: {clf.analyze(t)}\n")
