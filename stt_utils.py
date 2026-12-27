import re

# Whisper writes these on noise or music. They are never a real spoken
# command to Adam, so a phone clip holding only one of them is empty.
_WHISPER_FILLERS = frozenset({
    "thanks for watching",
    "thank you for watching",
    "thank you so much for watching",
    "thanks for watching everyone",
    "please subscribe",
    "like and subscribe",
    "like comment and subscribe",
    "don't forget to subscribe",
    "dont forget to subscribe",
    "subscribe to my channel",
    "subtitles by the amara org community",
})

def clean_stt_text(text):
    if not text:
        return text
    tokens = text.split()
    if len(tokens) == 1 and tokens[0].lower() == "you":
        return ""
    text = re.sub(r'^you[.,!?]*$', '', text, flags=re.IGNORECASE).strip()
    key = " ".join(re.findall(r"[a-z0-9']+", text.lower()))
    if key in _WHISPER_FILLERS:
        return ""
    return text