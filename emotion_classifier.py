from transformers import pipeline
import numpy as np

class EmotionClassifier:
    def __init__(self):
        self.classifier = None
        
        # Mapping GoEmotions/Standard labels to our 5 Vectors
        # Format: {label: {vector: impact_value}}
        self.emotion_map = {
            "joy": {"valence": 0.8, "arousal": 0.6, "stability": 0.7, "trust": 0.6, "curiosity": 0.3},
            "anger": {"valence": 0.1, "arousal": 0.9, "stability": 0.2, "trust": 0.1, "curiosity": 0.1},
            "fear": {"valence": 0.2, "arousal": 0.8, "stability": 0.1, "trust": 0.2, "curiosity": 0.2},
            "sadness": {"valence": 0.2, "arousal": 0.2, "stability": 0.4, "trust": 0.4, "curiosity": 0.1},
            "surprise": {"valence": 0.6, "arousal": 0.7, "stability": 0.5, "trust": 0.5, "curiosity": 0.9},
        }

    def analyze(self, text):
        """
        Analyzes text and returns a dictionary of the 5 emotional vectors.
        """
        if self.classifier is None:
            # Lazy load the model only when first needed
            self.classifier = pipeline("text-classification", model="bhadresh-savani/distilbert-base-uncased-emotion", top_k=None)
        
        results = self.classifier(text)[0]
        
        # Initialize vectors at neutral (0.5)
        vectors = {"stability": 0.5, "valence": 0.5, "arousal": 0.5, "curiosity": 0.5, "trust": 0.5}
        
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
        "I wonder why the stars look like that tonight."
    ]
    for t in test_texts:
        print(f"Text: {t} \nResult: {clf.analyze(t)}\n")