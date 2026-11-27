# /// script
# requires-python = ">=3.12"
# dependencies = ["numpy"]
# ///
"""Cut quiz fragments (2 / 7 / 20 s) from full tracks, Овощевоз-style.

Fragment start = the loudest 20 s window between 15% and 75% of the track
(usually the chorus). Override per track with "start" in SECTIONS.
Output: ~/Music/Квиз/Наше/<section>/<Answer> 1|2|3.mp3
"""

import subprocess
import sys
from pathlib import Path

import numpy as np

DJ = Path.home() / "Music/DJ"
OUT = Path.home() / "Music/Квиз/Наше"
LENGTHS = (2, 7, 20)
SR = 8000

# section -> list of (relative path in ~/Music/DJ, answer, optional start seconds)
SECTIONS: dict[str, list[tuple]] = {
    "Тренды 2024-25": [
        ("Trends/Sabrina Carpenter - Espresso.mp3", "Sabrina Carpenter - Espresso"),
        ("Trends/ROSÉ & Bruno Mars - APT..mp3", "ROSÉ & Bruno Mars - APT."),
        ("Trends/Lady Gaga & Bruno Mars - Die With A Smile.mp3", "Lady Gaga & Bruno Mars - Die With A Smile"),
        ("Trends/Billie Eilish - Birds of a Feather.mp3", "Billie Eilish - Birds of a Feather"),
        ("Trends/HUNTR X - Golden (KPop Demon Hunters).mp3", "HUNTR/X - Golden (KPop Demon Hunters)"),
        ("Trends/Betsy, Мария Янковская - Сигма Бой.mp3", "Betsy, Мария Янковская - Сигма бой"),
    ],
    "Дискотека 90-х": [
        ("Hits/Dr. Alban - Let The Beat Go On.mp3", "Dr. Alban - Let The Beat Go On"),
        ("Hits/01 Rhythm is a Dancer (7' Edit).flac", "Snap! - Rhythm Is a Dancer"),
        ("Hits/01. The Power.flac", "Snap! - The Power"),
        ("Hits/Scooter - Hyper Hyper.mp3", "Scooter - Hyper Hyper"),
        ("Hits/07. Haiducii - Dragostea Din Tei.flac", "O-Zone / Haiducii - Dragostea Din Tei (Нума-нума)"),
    ],
    "Рок-гимны": [
        ("Hits/Nirvana - Smells Like Teen Spirit.mp3", "Nirvana - Smells Like Teen Spirit"),
        ("Hits/09. The Cranberries - Zombie.flac", "The Cranberries - Zombie"),
        ("Hits/06. Evanescence - Bring Me To Life.flac", "Evanescence - Bring Me To Life"),
        ("Hits/04. The Killers - Mr. Brightside.flac", "The Killers - Mr. Brightside"),
        ("Hits/Rage Against The Machine - Killing In The Name.mp3", "Rage Against The Machine - Killing In The Name"),
        ("Hits/08. blink-182 - All The Small Things.flac", "blink-182 - All The Small Things"),
    ],
    "Кино и игры": [
        ("Hits/Dick Dale - Misirlou (Pulp Fiction).flac", "Dick Dale - Misirlou (Криминальное чтиво)"),
        ("Hits/The Immortals - Techno Syndrome (Mortal Kombat).mp3", "Mortal Kombat - Techno Syndrome"),
        ("Hits/Survivor - Eye Of The Tiger.mp3", "Survivor - Eye of the Tiger (Рокки)"),
        ("Hits/Kenny Loggins - Danger Zone.mp3", "Kenny Loggins - Danger Zone (Лучший стрелок)"),
        ("Hits/03. Axel F.flac", "Crazy Frog / Harold Faltermeyer - Axel F (Полицейский из Беверли-Хиллз)"),
        ("Hits/Simple Minds - Don't You (Forget About Me).mp3", "Simple Minds - Don't You (Forget About Me) (Клуб «Завтрак»)"),
    ],
    "Хип-хоп 2000-х": [
        ("HipHop RnB/50 Cent - In Da Club.mp3", "50 Cent - In Da Club"),
        ("HipHop RnB/Snoop Dogg - Drop It Like It's Hot.mp3", "Snoop Dogg - Drop It Like It's Hot"),
        ("HipHop RnB/Usher - Yeah!.mp3", "Usher - Yeah!"),
        ("Hits/Eminem - Lose Yourself.mp3", "Eminem - Lose Yourself"),
        ("HipHop RnB/Sean Paul - Temperature.mp3", "Sean Paul - Temperature"),
        ("HipHop RnB/Flo Rida - Low.mp3", "Flo Rida - Low"),
    ],
    "Русская классика": [
        ("Русское/017. Кино - Звезда по имени Солнце.flac", "Кино - Звезда по имени Солнце"),
        ("Русское/291. Сплин - Выхода нет.flac", "Сплин - Выхода нет"),
        ("Русское/019. Король и Шут - Прыгну со скалы.flac", "Король и Шут - Прыгну со скалы"),
        ("Русское/225. Ляпис Трубецкой - Ау-ау.flac", "Ляпис Трубецкой - Ау"),
        ("Русское/Иванушки International - Тучи.mp3", "Иванушки International - Тучи"),
        ("Русское/005. Ласковый Май - Белые розы.flac", "Ласковый май - Белые розы"),
    ],
}


def decode(path: Path) -> np.ndarray:
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"],
        capture_output=True,
        check=True,
    ).stdout
    return np.frombuffer(raw, dtype=np.float32)


def loudest_start(x: np.ndarray, win_s: int = 20) -> float:
    sec = len(x) // SR
    rms = np.sqrt(np.mean(x[: sec * SR].reshape(sec, SR) ** 2, axis=1))
    lo, hi = int(sec * 0.15), max(int(sec * 0.75) - win_s, int(sec * 0.15) + 1)
    cs = np.convolve(rms, np.ones(win_s), "valid")
    best = lo + int(np.argmax(cs[lo:hi]))
    # step back to a quieter second just before, so the fragment starts on an onset-ish edge
    return float(best)


def cut(src: Path, start: float, length: int, dst: Path) -> None:
    fade = min(0.3, length / 8)
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-ss", f"{start:.2f}", "-t", str(length), "-i", str(src),
         "-af", f"afade=t=in:d=0.05,afade=t=out:st={length - fade:.2f}:d={fade:.2f},loudnorm=I=-16:TP=-1.5",
         "-ar", "44100", "-b:a", "192k", str(dst)],
        check=True,
    )


def main() -> None:
    only = set(sys.argv[1:])
    for section, items in SECTIONS.items():
        if only and section not in only:
            continue
        d = OUT / section
        d.mkdir(parents=True, exist_ok=True)
        for item in items:
            rel, answer = item[0], item[1]
            src = DJ / rel
            if not src.exists():
                print(f"MISSING {src}")
                continue
            start = item[2] if len(item) > 2 else loudest_start(decode(src))
            safe = answer.replace("/", "∕")
            for i, length in enumerate(LENGTHS, 1):
                cut(src, start, length, d / f"{safe} {i}.mp3")
            print(f"{section:18} {start:6.1f}s  {answer}")


if __name__ == "__main__":
    main()
