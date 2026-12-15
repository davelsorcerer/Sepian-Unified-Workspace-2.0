"""The '0000000' glitch is gated on stability < 30%.

Above the threshold he must never glitch, however rattled; below it the
injector fires (probability 1 - stability), and the boundary layer's
floor matches so a breach queues the same text for the next mood write.
"""
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from emotion_engine import EmotionEngine, NOISE_THRESHOLD
from boundary import NOISE_FLOOR


def check(ok, label, detail=""):
    print(("  PASS  " if ok else "  FAIL  ") + label +
          (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        raise SystemExit(1)


print("Stability noise: zeros only below 30%")

check(NOISE_THRESHOLD == 0.3, "the injector threshold is 30%", NOISE_THRESHOLD)
check(NOISE_FLOOR == NOISE_THRESHOLD,
      "the boundary floor matches the injector threshold",
      f"{NOISE_FLOOR} != {NOISE_THRESHOLD}")

e = EmotionEngine()
random.seed(7)

e.update_emotion("stability", 0.31)
glitched = sum("0000000" in e.apply_stability_noise("mood") for _ in range(300))
check(glitched == 0, "31% stability never produces zeros", glitched)

e.update_emotion("stability", 0.30)
glitched = sum("0000000" in e.apply_stability_noise("mood") for _ in range(300))
check(glitched == 0, "exactly 30% is still glitch-free", glitched)

e.update_emotion("stability", 0.29)
glitched = sum("0000000" in e.apply_stability_noise("mood") for _ in range(300))
check(glitched > 0, "29% stability produces zeros", glitched)

e.update_emotion("stability", 0.1)
glitched = sum("0000000" in e.apply_stability_noise("mood") for _ in range(300))
check(glitched > 250, "10% stability glitches almost every turn", glitched)

print("\nALL PASS")
