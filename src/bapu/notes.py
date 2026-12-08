from dataclasses import asdict, dataclass


@dataclass
class Note:
    onset: float  # 秒
    offset: float
    pitch: int  # MIDI 音高
    velocity: int = 80

    @property
    def duration(self) -> float:
        return self.offset - self.onset

    def to_dict(self) -> dict:
        return asdict(self)
