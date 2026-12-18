"""Run in order: narration.py <.env> voice, then record.py (server on :8000), then compose.py out.mp4.

Narration for the StockTrack demo, one line per scene, voiced by ElevenLabs Brian."""
import base64, json, sys
from pathlib import Path
import httpx
from dotenv import dotenv_values

SCENES = [
    ("hook", "In Lagos, one hospital runs out of oxytocin, the drug that stops bleeding after childbirth, while another a few kilometres away watches the same drug expire on its shelf. The medicine exists. Nobody can see it. StockTrack is an agent that watches every store in the network, and moves stock before anyone runs out."),
    ("coord", "Ngozi coordinates eleven facilities. Her page opens with the answer: what needs her today. The agent has already matched Ikorodu's shortage to spare stock at Maryland, and it shows its working. Every other facility was ruled out by a hard safety rule."),
    ("store", "Bisi runs the store at Ikorodu General Hospital. One line tells her what matters: which items won't last until the next delivery."),
    ("chat", "She doesn't fill in forms. She types the way she talks in the WhatsApp group, in Pidgin. StockTrack turns it into entries she checks before anything is saved."),
    ("bincard", "Paper bin cards work too. The agent reads the photo line by line, and checks whether the balances add up."),
    ("kemi", "Now the proactive part. At Maryland, pharmacist Kemi gets a message she never asked for. Ikorodu is short, and her spare stock would otherwise expire. After Bisi's update, the agent corrects its own request. One tap approves it, and the units are reserved in the ledger."),
    ("rider", "Oxytocin needs the cold chain, so Musa, the rider, can't set off until he confirms the cold box is packed."),
    ("offline", "At Ikorodu the network drops. Bisi confirms the delivery anyway. It's saved on her phone, and syncs exactly once when the signal returns. The agent tells each side at every step."),
    ("impact", "We replayed ninety days across ten simulated networks. With StockTrack, stockout days fell by a third, and expired stock by sixty-three percent. We also report the cost: more trips mean more transport emissions."),
    ("audit", "Underneath is a double-entry ledger. Every unit is accounted for, and mistakes are reversed, never erased."),
    ("close", "StockTrack. Medicine that exists should reach the people who need it."),
]
VOICE = "nPczCjzI2devNBz1zQrb"  # Brian

if __name__ == "__main__":
    env, out = Path(sys.argv[1]), Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    key = dotenv_values(env)["ELEVENLABS_API_KEY"]
    only = set(sys.argv[3:])
    for name, text in SCENES:
        if only and name not in only:
            continue
        if (out / f"{name}.mp3").exists() and not only:
            continue
        r = httpx.post(
            f"https://api.elevenlabs.io/v1/text-to-speech/{VOICE}/with-timestamps",
            headers={"xi-api-key": key},
            json={"text": text, "model_id": "eleven_multilingual_v2",
                  "voice_settings": {"stability": 0.5, "similarity_boost": 0.8, "style": 0.15, "use_speaker_boost": True}},
            timeout=120,
        )
        if r.status_code != 200:
            print(name, r.status_code, r.text[:300]); sys.exit(1)
        j = r.json()
        (out / f"{name}.mp3").write_bytes(base64.b64decode(j["audio_base64"]))
        (out / f"{name}.json").write_text(json.dumps({"text": text, "alignment": j["alignment"]}))
        print("voiced", name)
