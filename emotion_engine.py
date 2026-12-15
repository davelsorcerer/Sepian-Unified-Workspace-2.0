import random

# The zeros only appear once stability is below 30%.
NOISE_THRESHOLD = 0.3


class EmotionEngine:
    def __init__(self):
        # Initial state: Balanced and stable
        self.state = {
            "stability": 1.0,   # 0.0 (Panic) to 1.0 (Zen)
            "valence": 0.5,     # 0.0 (Cold/Angry) to 1.0 (Warm/Happy)
            "arousal": 0.5,     # 0.0 (Bored/Sleepy) to 1.0 (Excited/Hectic)
            "curiosity": 0.2,   # 0.0 (Literal) to 1.0 (Exploratory)
            "trust": 0.5,       # 0.0 (Cautious) to 1.0 (Open)
            "love": 0.5         # 0.0 (Cold) to 1.0 (Devoted)
        }
        self.baseline_temp = 0.2

    def update_emotion(self, vector, value):
        """Update a specific emotional vector, clamped between 0 and 1."""
        if vector in self.state:
            self.state[vector] = max(0.0, min(1.0, value))

    def get_dynamic_temperature(self):
        """
        Maps Curiosity to Temperature:
        Baseline (0.0) -> 0.2
        Interested (0.5) -> 0.4
        Highly Curious (1.0) -> 0.8
        """
        curiosity = self.state["curiosity"]
        # Linear interpolation between 0.2 and 0.8
        return self.baseline_temp + (curiosity * 0.6)

    def apply_stability_noise(self, text):
        """
        Injects '0000000' noise into the text once stability drops below
        30%. Above that he is rattled at most, not glitching. Below it,
        the lower the stability, the higher the chance of injection.
        """
        stability = self.state["stability"]
        if stability >= NOISE_THRESHOLD:  # 30% or better -> no zeros
            return text
        
        # Probability of noise increases as stability drops
        # At stability 0.2, there's an 80% chance of noise
        noise_chance = 1.0 - stability
        
        if random.random() < noise_chance:
            # Inject noise at the start or end of the string
            noise = " 0000000 "
            return f"{noise}{text}{noise}"
        
        return text

    def get_current_state(self):
        return self.state

# Simple test block
if __name__ == "__main__":
    engine = EmotionEngine()
    
    print(f"Baseline Temp: {engine.get_dynamic_temperature():.2f}")
    
    engine.update_emotion("curiosity", 1.0)
    print(f"Curious Temp: {engine.get_dynamic_temperature():.2f}")
    
    engine.update_emotion("stability", 0.1)
    print(f"Low Stability Text: {engine.apply_stability_noise('I am feeling a bit shaky.')}")