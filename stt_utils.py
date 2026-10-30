import re

def clean_stt_text(text):
    if not text:
        return text
    tokens = text.split()
    if len(tokens) == 1 and tokens[0].lower() == "you":
        return ""
    return re.sub(r'^you[.,!?]*$', '', text, flags=re.IGNORECASE).strip()