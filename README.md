# bapu 扒谱

把一首歌变成能读的谱：分离主唱、和声、吉他、贝斯、钢琴与鼓，找拍子和小节线，转写旋律、低音、吉他与和弦，判断调性，输出简谱、五线谱、和弦级数谱和 MIDI。

```
机さする.mp3  →  G 大调 · ♩120 · 4/4 · 118 小节
                 简谱 / MusicXML / 和弦级数谱 / MIDI / 8 条分轨
```

一首 4 分钟的歌在 RTX 3090 上大约 70 秒。

## 运行

需要 Python 3.12、[uv](https://docs.astral.sh/uv/)、pnpm、ffmpeg，最好有 NVIDIA 显卡。

```sh
uv sync
cd web && pnpm install && pnpm build && cd ..
uv run bapu-server          # 打开 http://127.0.0.1:8765
```

开发前端时另开 `cd web && pnpm dev`（5173 端口，/api 代理到 8765）。

只要文件不要界面：

```sh
uv run bapu song.mp3                  # 输出到 out/song/
uv run bapu song.mp3 --tempo 0.5      # 速度判成两倍时减半
uv run bapu song.mp3 --key Eb --shift 1
```

首次运行会下载模型权重：SOME 约 435MB 放在 `~/.cache/bapu/some/`；分轨模型放在 `~/.cache/bapu/separator/`（`BS-Roformer-SW.ckpt` 与 `bs_roformer_karaoke_frazer_becruily.ckpt`，由 audio-separator 下载），beat_this 约 80MB 放在 `~/.cache/torch/hub/checkpoints/`。下载卡住时可以用 curl 手动放进对应目录，文件名见报错信息。

吉他转写用 [MuScriptor](https://github.com/muscriptor/muscriptor) medium（约 1.2GB）。它的权重是 **CC BY-NC 4.0（禁止商用）**，在 Hugging Face 上需要先 `uvx hf auth login` 并在 [模型页](https://huggingface.co/MuScriptor/muscriptor-medium) 同意条款；拿不到时吉他自动改用 basic-pitch。

## 输出

| 文件 | 内容 |
|---|---|
| `jianpu.txt` | 简谱文本，带和弦级数 |
| `chords.txt` | 和弦谱，每小节写和弦名与级数 |
| `score.musicxml` | 人声旋律五线谱与和弦记号，可导入 MuseScore / Sibelius |
| `melody_quantized.mid` | 量化后的旋律 |
| `transcription.mid` | 主唱、贝斯、吉他、钢琴、其他乐器的原始转写，速度曲线跟随原曲拍点，导入 DAW 能和原音频对齐 |
| `stems/*.wav` | vocals（全部人声）/ lead（主唱）/ backing（和声）/ drums / bass / guitar / piano / other / accompaniment |
| `score.alphatex` | 乐谱（alphaTex），每个声部一轨：人声（按吉他指法）、贝斯（四弦）、吉他（六弦），钢琴和其他只有音高；带调号和和弦名。小节与 `analysis.json` 一一对应，同样内容在 `analysis.json` 的 `alphatex` |
| `analysis.json` | 编排结果：调性、速度、拍点、和弦、各小节的事件、乐谱，界面读这个 |
| `raw.json` | 模型推理的缓存：拍点和各声部的原始音符（秒级，没量化）。卷帘和 MIDI 试听用的音符从这里取 |

## 界面

- **乐谱 / 和弦谱 / 卷帘**三个视图，播放时光标跟着走，点音符跳转。
- **乐谱**：先选声部（人声、贝斯、吉他、钢琴、其他，可多选，多声部上下对齐），再选形式（五线、六线、简谱，可叠加）。
  人声、贝斯、吉他排了指法，能显示六线谱；钢琴和其他只有五线和简谱。可以下载 Guitar Pro（.gp）文件。
- **播放**：原曲、四个分轨、三轨 MIDI（旋律按谱面量化后的音、贝斯、伴奏，采样音色）和节拍器同步混音。
  一键预设：原曲 / 分轨 / MIDI / 对照（伴奏分轨 + 旋律 MIDI，用 MIDI 代替歌手，最容易听出扒错的音）。
  空格播放，← → 跳小节，混音器通道单击开关、双击独奏。

## 流程

| 环节 | 做法 |
|---|---|
| 声部分离 | BS-Roformer-SW 分 6 轨（vocals / drums / bass / guitar / piano / other），再用 BS-Roformer karaoke 模型把 vocals 拆成主唱与和声 |
| 节拍 | beat_this 出拍点和强拍 → 动态规划逐小节定位小节线（允许段落衔接处的插入小节），和声变化位置辅助 |
| 主唱旋律 | [YourMT3+](https://github.com/mimbres/YourMT3)（多乐器转写模型，只取歌声），只用主唱轨；「保留经过音」再用 CREPE 音高切分、校正。没装 `tools/YourMT3` 时退回 [SOME](https://github.com/openvpi/SOME)（推理代码移植在 `src/bapu/third_party/some/`）加碎片合并 |
| 低音 | basic-pitch（ONNX）转写后单音化 |
| 吉他 | MuScriptor 在吉他分轨上转写，限定只输出吉他类乐器 |
| 六线谱 | 十六分网格量化后，Viterbi 选弦和品：状态是「按法 + 左手把位」，换把收代价，每根弦一个音、跨度 ≤4 品、弦不交叉是硬约束；权重在 GuitarSet 上调过；人声、贝斯用同样的指法算法，节奏沿用简谱那份量化（三连音照写） |
| 钢琴 / 其他 | basic-pitch 多音转写；分轨比原曲低 30dB 以上视为没有这件乐器 |
| 和弦 | 吉他、钢琴、其他三轨（其他轨权重减半）合起来的逐拍音级向量 × 9 种和弦模板，低音区分转位，Viterbi 平滑（小节中间换和弦有代价） |
| 调性 | 音级分布与 Albrecht–Shanahan / Temperley 模板做相关，关系大小调用主和弦时长与结尾落音区分 |
| 量化 | 每拍 12 tick，逐拍在十六分与三连音网格间选择；短于半拍的空隙并入前一音 |
| 记谱 | 所有声部写成一份 alphaTex（每个声部一轨），前端用 alphaTab 画，声部和形式（五线 / 六线 / 简谱）随意组合；人声、贝斯、吉他排了指法，能显示六线谱。人声、贝斯的节奏（包括三连音）和 `jianpu.txt`、MusicXML 是同一份。另用 music21 导出 MusicXML 供下载 |

模型推理的结果缓存在 `raw.json`（带版本号，分轨或转写方式改了会自动重跑），改速度倍数、拍号、小节线位置、调时只重跑编排。界面上改这些只重写 `analysis.json`，约 0.15 秒；MIDI、MusicXML 等供下载的文件等到点下载时才按当前选项生成（最慢的 MusicXML 约半秒）。命令行每次都把全部文件写出来。原始音符不随这些选项变，不放进 `analysis.json`：界面每首歌从 `/api/jobs/{id}/parts` 取一次，重新编排只换 `analysis.json` 那一份。

声部、分轨、导出文件各是一张表：`pipeline.PARTS`（名字、用哪条分轨、转写方法、音色、调弦，谁是旋律和低音）、`separate.STEM_LABELS`、`pipeline.EXPORTS`（文件名、下载菜单里的名字、写法）。界面上的声部名、混音器里的音轨和下载菜单都是后端照这三张表列出来的（`/api/jobs/{id}/parts`、`/api/jobs/{id}/files`），加一个声部或一种导出只改表，不用改前端。

## 准确度

`scripts/make_testset.py` 把 [POP909](https://github.com/music-x-lab/POP909-Dataset) 的 MIDI 加上鼓和贝斯，用 FluidSynth 渲染成有标准答案的音频；`scripts/evaluate.py` 跑完整流程并打分。需要先把 POP909 解压到 `data/`，FluidSynth 和 GeneralUser GS 音色库放到 `tools/`。

12 首合成曲上的结果：

| 指标 | 结果 |
|---|---|
| 拍点 F 值 | 0.945（10 首 1.0，另 2 首速度判成两倍） |
| 小节线 F 值 | 0.64 |
| 调性（MIREX 加权） | 0.825（9 首全对，3 首是关系大小调之争） |
| 和弦根音 / 大小三 | 90.6% / 85.7% |
| 旋律音符 F 值（纯旋律音轨） | 0.94 |

合成曲里没有真人声。真实歌曲的主唱转写用 [MIR-ST500](https://github.com/york135/singing_transcription_ICASSP2021)（500 首流行歌的主唱音符标注，#401–500 为测试集）：`scripts/download_mirst500.py` 下载标注，并按链接从 YouTube 下载音频到 `data/MIR-ST500/audio/`，失效的链接记在 `failed.txt`；`scripts/eval_vocal.py` 打分。

MIR-ST500 测试集前 16 首（401–420 中仍能下载的），主唱轨上的音符 F 值（起音 ±50ms，音高 ±50 音分）：

| 方法 | COnPOff | COnP | COn |
|---|---|---|---|
| basic-pitch + CREPE（旧） | 0.154 | 0.334 | 0.485 |
| ROSVOT | 0.162 | 0.251 | 0.334 |
| SOME | 0.292 | 0.505 | 0.627 |
| SOME + 碎片合并（没装 YourMT3 时） | 0.322 | 0.580 | 0.652 |
| SOME + 保留经过音 | 0.300 | 0.536 | 0.643 |
| **YourMT3+（只取歌声，不做后处理；现在）** | **0.492** | **0.683** | **0.742** |
| YourMT3+ + 碎片合并 | 0.471 | 0.673 | 0.733 |
| YourMT3+ + 保留经过音的后处理（界面里「保留经过音」） | 0.479 | 0.676 | 0.736 |

SOME 常把一个长音切成几段（同音高没有重新起音、滑音和颤音的碎片），`vocal.refine()` 依据交界处的起音强度合并这些碎片。参数在这 16 首上用两折交叉验证选：两折选出的参数相同，表中是留出折的分数。数据只有 16 首，换一批歌分数可能略低。用 CREPE 音高替换 SOME 的音高反而变差（COnP 0.494），默认关闭。

MIR-ST500 的标注习惯把快速经过音、装饰音并进一个长音，默认参数照它调，快歌里八分音符长的经过音也会被并掉（比如 71→69→67 记成一个 69）。界面上的「保留经过音」用另一组后处理（`vocal.DETAIL`）：两段都是唱出来的音就不合并，判断依据是 CREPE 音高里有至少 0.1 秒的平台（起伏不超过 0.45 个半音）落在这一段的半音上，平台可以比 SOME 的段起点早 0.1 秒；音高有起伏、凑不出平台的段，0.2 秒以上且一半的帧在自己的半音上也算。SOME 音高落在两个半音中间时，段里有两个不同半音的平台就切成两个音（两个音被平均成了一段），否则改用 CREPE 的音符主体音高（滑音被平均）；合并前 CREPE 平稳落在另一个半音上的段也改信 CREPE。在这个数据集上分数低一些，但更接近实际唱的音。两个版本转写时都存进 raw.json，切换只重新编排。

带滑音的经过音只有一小半时间停在自己的音高上，SOME 的边界又常比实际换音晚几十毫秒（音高在换字之前就滑到了下一个音），所以要找平台，不能只数这一段里有多少帧在格上。音符边界仍用 SOME 的：挪到 CREPE 的换音处，COn 从 0.643 掉到 0.610。CREPE 的音高取 viterbi 路径附近的概率加权平均（`melody.pitch_track`）：torchcrepe 自带的解码会加 ±20 音分的随机抖动，同一首歌每次转写出的「保留经过音」结果都不一样。

用 karaoke 拆出的主唱轨比用全部人声轨略好（SOME 的 COnP 0.505 对 0.492）。ROSVOT 只用于对比，要在 `tools/ROSVOT/` 里单独建 Python 环境。

[YourMT3+](https://github.com/mimbres/YourMT3)（多乐器转写，YPTF.MoE+Multi 权重，经 [mt3-infer](https://pypi.org/project/mt3-infer/) 加载）只取它的歌声音符，16 首里每一首的 COnP 都比 SOME 高。它的训练数据包含 MIR-ST500 的训练集（不含这里用的测试集），标注风格同源，换别的歌优势可能小一些。它的音符本身切得就准，refine 的两种后处理都让分数略降。依赖 transformers 4.39，和 bapu 分开装在 `tools/YourMT3/.venv`，由 `scripts/vocal_runners/yourmt3_infer.py` 在子进程里跑：

```powershell
cd tools/YourMT3
uv venv -p 3.12 .venv
uv pip install -p .venv/Scripts/python.exe "mt3-infer[torch]==0.2.0" librosa
uv pip install -p .venv/Scripts/python.exe torch==2.7.1 torchaudio==2.7.1 torchvision==0.22.1 --index-url https://download.pytorch.org/whl/cu126 --reinstall-package torch --reinstall-package torchaudio --reinstall-package torchvision
uv pip install -p .venv/Scripts/python.exe transformers==4.39.3
```

权重约 536MB，第一次运行时下载到 `tools/YourMT3/checkpoints/`。YourMT3 的代码是 GPL-3.0。

吉他用 [GuitarSet](https://zenodo.org/records/3371780)（6 位吉他手 × 60 段木吉他录音，每个音标了弦号）：把 `annotation.zip` 和 `audio_mono-mic.zip` 解压到 `data/GuitarSet/`，`scripts/eval_guitar.py` 打分。05 号吉他手（60 段）为测试集：

| 转写 | COnP | COnPOff |
|---|---|---|
| basic-pitch | 0.838 | **0.612** |
| **MuScriptor（现在）** | **0.885** | 0.480 |

| 指法：与真人选的弦和品相同的比例（真实音符输入，按段平均） | 伴奏 | 独奏 | 全部 |
|---|---|---|---|
| 每个音取最低品位 | 0.470 | 0.202 | 0.336 |
| **Viterbi（权重在 00–04 号上调）** | **0.693** | **0.495** | **0.594** |

`scripts/check_alphatex.mjs` 用前端同版本的 alphaTab 检查 alphaTex 能否解析。

已知的弱点：

- 速度倍数：慢歌常被判成两倍速，界面上点「÷2」修正。
- 小节线偶尔整体错开半小节，用「小节线 ‹ ›」挪一拍或两拍。
- 关系大小调（如 C 大调 / A 小调）有时判反，不影响简谱的「1=」和五线谱调号。
- 钢琴、其他声部是复音转写直接量化到十六分网格，没有分声部，读起来比人声和贝斯乱。
- 拍号只支持 x/4，6/8 等复合拍子会被当成 3/4 或 2/4。
- 六线谱只按标准调弦、不加变调夹，没有推弦、滑音等技巧记号；GuitarSet 是木吉他独奏，混音里的失真电吉他没有评测。
- 分轨模型和 MuScriptor 对「哪些是吉他」可能判断不一致：钢琴为主的歌，吉他轨里会混进钢琴，六线谱会出现钢琴式的和弦排法。
