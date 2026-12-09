import os, warnings
warnings.filterwarnings("ignore")
import numpy as np

def analyze(filepath):
    """Return dict: bpm, camelot, energy (0-10), lufs, duration."""
    import librosa
    y, sr = librosa.load(filepath, sr=22050, mono=True, duration=90)
    if len(y) < sr * 10:
        raise RuntimeError("audio too short to analyze")

    # BPM
    onset_env = librosa.onset.onset_strength(y=y, sr=sr)
    tempo = librosa.beat.beat_track(onset_envelope=onset_env, sr=sr)[0]
    bpm = float(np.atleast_1d(tempo)[0])
    # DJ convention: keep BPM in 70-180 range (double/halve otherwise)
    while bpm < 70: bpm *= 2
    while bpm > 180: bpm /= 2

    # Key via chroma + Krumhansl profiles
    chroma = librosa.feature.chroma_cqt(y=y, sr=sr)
    chroma_mean = chroma.mean(axis=1)
    major_p = np.array([6.35,2.23,3.48,2.33,4.38,4.09,2.52,5.19,2.39,3.66,2.29,2.88])
    minor_p = np.array([6.33,2.68,3.52,5.38,2.60,3.53,2.54,4.75,3.98,2.69,3.34,3.17])
    keys = ["C","C#","D","D#","E","F","F#","G","G#","A","A#","B"]
    best_score, best_idx, best_mode = -1, 0, "maj"
    for i in range(12):
        for prof, mode in ((major_p, "maj"), (minor_p, "min")):
            score = np.corrcoef(chroma_mean, np.roll(prof, i))[0,1]
            if score > best_score:
                best_score, best_idx, best_mode = score, i, mode
    camelot = CAMELOT[best_mode][best_idx]
    key_str = f"{keys[best_idx]} {best_mode}"

    # Energy: RMS in dB -> 0-10
    rms = librosa.feature.rms(y=y).mean()
    db = float(librosa.amplitude_to_db([rms])[0])
    energy = float(np.clip((db + 60) / 6.0, 0, 10))

    # Loudness (approx LUFS from RMS db)
    lufs = db - 3.0

    return {"bpm": round(bpm,1), "key": key_str, "camelot": camelot,
            "energy": round(energy,1), "lufs": round(lufs,1)}

CAMELOT = {
 "maj": ["8B","3B","10B","5B","12B","7B","2B","9B","4B","11B","6B","1B"],
 "min": ["5A","12A","7A","2A","9A","4A","11A","6A","1A","8A","3A","10A"],
}
