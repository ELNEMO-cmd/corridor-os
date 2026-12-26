"""Reproducible, silent PCM ASR benchmark. Run with ~/.venvs/fw/bin/python -B."""
import argparse
import json
from pathlib import Path
import resource
import time
import wave

from asistan.fw_worker import Decoder


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('wav', type=Path)
    p.add_argument('--model', type=Path, default=Path.home()/'models/fw-turbo')
    p.add_argument('--threads', type=int, default=16)
    p.add_argument('--repeat', type=int, default=3)
    p.add_argument('--language', default='tr')
    args = p.parse_args()
    with wave.open(str(args.wav)) as f:
        if (f.getnchannels(), f.getsampwidth(), f.getframerate()) != (1, 2, 16000):
            p.error('16 kHz mono PCM16 WAV required')
        pcm = f.readframes(f.getnframes())
    start = time.monotonic()
    decoder = Decoder(args.model, args.language, args.threads)
    print(json.dumps(dict(load_s=time.monotonic()-start, threads=args.threads)), flush=True)
    for i in range(args.repeat):
        start = time.monotonic()
        text = decoder(pcm)
        seconds = time.monotonic()-start
        print(json.dumps(dict(repeat=i, audio_s=len(pcm)/32000, seconds=seconds,
            text=text, loadavg=__import__('os').getloadavg(),
            peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss), ensure_ascii=False), flush=True)


if __name__ == '__main__': main()
