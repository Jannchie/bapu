from dataclasses import asdict, dataclass

MAX_BEND = 3  # 推弦最多推高几个半音


@dataclass
class Note:
    onset: float  # 秒
    offset: float
    pitch: int  # MIDI 音高
    velocity: int = 80
    lyric: str | None = None  # 挂在这个音上的字（歌词对齐后才有）；None：没有字，或接着唱前一个字

    # 奏法（articulation.annotate 从主唱音高曲线上认出来的，不存进 raw.json）
    link: str | None = None  # 怎么连到下一个音："legato" 击弦 / 勾弦，"slide" 滑音，"bend" 推弦 / 放回（只有吉他有）
    slide_in: str | None = None  # 从 "below" / "above" 滑进来
    slide_out: str | None = None  # 收尾滑下去 "down" / 滑上去 "up"
    vibrato: bool = False

    @property
    def duration(self) -> float:
        return self.offset - self.onset

    def to_dict(self) -> dict:
        d = asdict(self)
        for k in ("lyric", "link", "slide_in", "slide_out", "vibrato"):
            if not d[k]:
                del d[k]
        return d
