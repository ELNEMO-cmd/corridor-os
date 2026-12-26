"""Private persistent CPU ASR worker, also importable for reproducible PCM benchmarks."""
import os
os.environ["CUDA_VISIBLE_DEVICES"] = ""
import base64
import json
import sys

PROMPT = "Jarvis. Tarayıcıyı aç. Tarayıcıyı kapat. Brave'i aç. Brave'i kapat. Chrome'u aç. Terminali aç. Terminali kapat. Sesi kıs. Saat kaç? Dosya gezgini."


class Decoder:
    def __init__(self, path, language="tr", threads=16):
        import onnxruntime
        onnxruntime.disable_telemetry_events()
        from faster_whisper import WhisperModel
        self.language = None if language == "auto" else language
        self.model = WhisperModel(str(path), device="cpu", compute_type="int8",
                                  cpu_threads=threads, num_workers=1, local_files_only=True)

    def __call__(self, pcm):
        import numpy as np
        if len(pcm) % 2 or len(pcm) > 16000 * 2 * 120:
            raise ValueError("Invalid s16le PCM")
        if not pcm:
            return ""
        # Avoid PyAV: decode_audio(file) is incompatible in the installed environment.
        audio = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
        segments, _ = self.model.transcribe(audio, language=self.language, beam_size=1,
                    initial_prompt=PROMPT, vad_filter=True, condition_on_previous_text=False,
                    temperature=0, best_of=1, without_timestamps=True,
                    repetition_penalty=1.1, no_repeat_ngram_size=3, max_new_tokens=128)
        return " ".join(s.text.strip() for s in segments).strip()


def main():
    decoder = Decoder(sys.argv[1], sys.argv[2], int(sys.argv[3]))
    print('{"ready":true}', flush=True)
    for line in sys.stdin.buffer:
        try:
            req = json.loads(line)
            pcm = base64.b64decode(req["pcm"], validate=True)
            result = dict(text=decoder(pcm))
        except (ValueError, KeyError, RuntimeError):
            result = dict(error="asr_failed")
        print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
