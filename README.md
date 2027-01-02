# bapu 扒谱

把一首歌变成能读的谱：分离主唱、和声、吉他、贝斯、钢琴与鼓，找拍子和小节线，转写旋律、低音、吉他与和弦，判断调性，输出简谱、五线谱、和弦级数谱和 MIDI。

```
机さする.mp3  →  G 大调 · ♩120 · 4/4 · 118 小节
                 简谱 / MusicXML / 和弦级数谱 / MIDI / 8 条分轨
```

一首 4 分钟的歌在 RTX 3090 上大约 70 秒。

仓库里有两个程序，只靠 `out/library/` 里的文件交接：

| 目录 | 做什么 | 需要 |
|---|---|---|
| `player/` | **播放器**：曲库、谱面、指板、移位、跟着录音播放 | Node 22.18 以上 |
| `desktop/` | **桌面应用**：把播放器装进 Electron，不含扒谱 | 同上 |
| `src/bapu/`、`web/` | **扒谱**：分轨、转写、编排，和它的界面 | Python、最好有显卡 |

## 播放器

```sh
pnpm install && pnpm build
pnpm player                 # 打开 http://localhost:8766
```

不需要 Python。拖入 Guitar Pro（gp / gp3 / gp4 / gp5 / gpx）或 alphaTex 文件就进曲库。`node player/server/main.ts --library <文件夹> --port <端口>` 换曲库位置和端口。只能在本机打开。

扒好的歌和 PDF 谱由扒谱这边放进曲库，之后播放器自己就能读：

```sh
uv run bapu-publish         # 全部；只更新有变化的
uv run bapu-publish <id>    # 指定几首，在播放器里移除过的也放回来
```

曲库里每首歌一个文件夹，`song.json` 写着曲名、谱和录音在哪、谱和录音怎么对上，格式见 `src/bapu/publish.py` 开头。Guitar Pro 文件和录音留在原处，不拷贝；在播放器里移除只是不再显示，文件不删。

### 桌面应用

```sh
pnpm desktop                        # 直接打开，用仓库里的 out/library
pnpm --filter bapu-desktop dist     # 打 Windows 安装包，在 desktop/release/
```

拖进窗口、左上角菜单“打开乐谱”、资源管理器右键“打开方式”都能打开谱。装好的应用默认用自己的空曲库，在左上角菜单“选择曲库文件夹”里换成 `out/library` 就能看到扒好的歌；`bapu-publish` 放进新歌后，切回窗口就会出现。安装包没有签名，第一次安装时 Windows 会提示来源未知。

装好的应用打开时和之后每 6 小时查一次 [Releases](https://github.com/Jannchie/bapu/releases)，在后台下好新版本，标题栏上出现“重启并更新”；不点就在退出时装。

发版只要推一个标签，版本号以标签为准，GitHub Actions 会测试、打包、写更新说明并发布：

```sh
git tag v1.2.3 && git push origin v1.2.3
```

图标的原稿在 `desktop/build/svg/`，改了要重新做成 `icon.ico`、`score.ico`（16 用 16 的那张，24、32 用 32 的，其余用 256 的）。

### 开发

开发时 `pnpm player` 开着，另开 `pnpm --filter bapu-player dev`（5174 端口）。`pnpm --filter bapu-player test` 测试服务。

## 扒谱

需要 Python 3.12、[uv](https://docs.astral.sh/uv/)、pnpm、ffmpeg，最好有 NVIDIA 显卡。

```sh
uv sync
pnpm install && pnpm build
uv run bapu-server          # 打开 http://127.0.0.1:8765
```

开发前端时另开 `pnpm --filter web dev`（5173 端口，/api 代理到 8765）。谱面、指板这些两边共用的代码在 `player/src/`，`web` 从那里引入。

只要文件不要界面：

```sh
uv run bapu song.mp3                  # 输出到 out/song/
uv run bapu song.mp3 --tempo 0.5      # 速度判成两倍时减半
uv run bapu song.mp3 --key Eb --shift 1
```

核对扒好的谱：拿谱和分轨的录音比，列出可疑的小节、谱上写的音和听到的音，不改谱。

```sh
uv run bapu-check <任务 id>                 # 每个声部列最可疑的 12 小节
uv run bapu-check <任务 id> --part vocals   # 只看一个声部；--json 输出全部，--raw 核对另一份转写结果
```

人声、贝斯对照 CREPE 音高曲线，吉他和关联了原曲的 MIDI 对照 basic-pitch；钢琴和「其他」扒的时候用的就是 basic-pitch，不核对。没有冲突不等于正确，MIDI 尤其如此：它可能本来就是模型扒的，拿 basic-pitch 去核对 basic-pitch 扒的 MIDI，自然处处对得上。所以 MIDI 只看「对不上」的地方。

换方法重扒一个声部（人声或吉他），也可以只重扒几小节：

```sh
uv run bapu-redo <任务 id> guitar                       # 用默认方法重扒，存成候选，和现在的比较
uv run bapu-redo <任务 id> guitar --method basic_pitch  # 换别的方法
uv run bapu-redo <任务 id> guitar --method lead         # 只有一条旋律的主音吉他：沿音高曲线扒，能认推弦、滑音
uv run bapu-redo <任务 id> guitar --bars 5-8            # 只重扒第 5–8 小节
uv run bapu-redo <任务 id> guitar --apply muscriptor    # 换成这个候选；--apply previous 换回去
```

不加 `--apply` 不会改谱。手改过的声部不替换。比较时如果候选用的就是核对的模型，「对得上」标成不算数。以前扒的歌不会自动重扒，吉他有问题的用这个命令换。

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
- **曲库**：可搜索。批量导入的谱按文件夹分类，自己添加的在最上面。
- **版面**：乐谱和吉他谱页的「版面」调谱纸宽度（A4 或铺满，铺满时一行放更多小节）和音符大小（70%–160%），跨曲子记住。纸已经占满页面时没有宽度可选。
- **移位**：乐谱和吉他谱页的「移位」把一条弦乐器声部升降八度，或者音高不变、换到低 / 中 / 高或指定的把位弹，指法自动重排。谱面、指板、合成音和导出的 .gp 一起变，录音和原文件不变，按歌记住。超出指板的音留在原来的八度，用橙色标出。
- **指板**：乐谱和吉他谱页的「指板」打开跟着播放走的指板图，叠三层：全曲用到的位置、手在当前把位里接下来的音（马上要弹的描粗）、正在响的音和弦，可以分别关掉。圆点上写音名或唱名，唱名用和谱上一致的简谱数字。
  按把位分段：手不用移动就能弹完的一串音算一段，换把前两拍用虚线框出要去的把位。
  滑弦、击勾弦、推弦、揉弦、闷音、泛音等照谱标出：滑弦时圆圈沿弦滑到目标品，推弦时弦跟着弯，闷音画叉。
- **吉他谱**：拖入 Guitar Pro 文件（gp / gp3 / gp4 / gp5 / gpx）或 Guitar Pro 导出的六线谱 PDF，存进曲库，不经过转写，用 alphaTab 播放。
  可变速、循环（在谱面上拖选一段则只循环这一段）、加预备拍和节拍器，各轨可调音量或独奏，也可以只放显示的轨。空格、← →、[ ] 与扒谱时相同。
  带演奏示范、伴奏录音的谱可以换成录音播放，光标跟着走；没和谱对齐的录音只能听，不显示光标。选「对比」时左声道放合成、右声道放录音，可以只放其中几轨来核对。
- **PDF** 只支持带文字和矢量图形的（单轨或几把吉他的合谱），扫描件和图片不支持。曲库里存的是原文件，每次打开时还原，能下载为 .gp。
  每小节核对时值与拍号，有简谱时再逐音对照，没通过的小节列在页头。

## 流程

| 环节 | 做法 |
|---|---|
| 声部分离 | BS-Roformer-SW 分 6 轨（vocals / drums / bass / guitar / piano / other），再用 BS-Roformer karaoke 模型把 vocals 拆成主唱与和声 |
| 节拍 | beat_this 出拍点和强拍 → 动态规划逐小节定位小节线（允许段落衔接处的插入小节），和声变化位置辅助 |
| 主唱旋律 | [YourMT3+](https://github.com/mimbres/YourMT3)（多乐器转写模型，只取歌声），只用主唱轨；「保留经过音」再用 CREPE 音高切分、校正。没装 `tools/YourMT3` 时退回 [SOME](https://github.com/openvpi/SOME)（推理代码移植在 `src/bapu/third_party/some/`）加碎片合并 |
| 低音 | basic-pitch（ONNX）转写后单音化 |
| 吉他 | MuScriptor 在吉他分轨上转写，限定只输出吉他类乐器。它会失控（无声处照写、一瞬间写几十个音），所以每 5 秒独立转写，去掉无声处和重复的音，仍失控的段改用 basic-pitch |
| 连奏、滑音 | 回看主唱的 CREPE 音高曲线：两个音之间声音没断、没重新咬字才算连着，走得快记击弦 / 勾弦，慢记滑音；另认滑入、滑出和颤音（`articulation.py`）。连着的两个音指法排在同一根弦上，排不进就不标。只有人声有；阈值是对照曲线定的，没有标注数据可打分 |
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
| YourMT3+（只取歌声，跑一遍） | 0.492 | 0.683 | 0.742 |
| **YourMT3+ 错开起点跑四遍投票（现在）** | **0.523** | **0.709** | **0.753** |
| YourMT3+ 跑一遍 + 碎片合并 | 0.471 | 0.673 | 0.733 |
| YourMT3+ 跑一遍 + 保留经过音的后处理（界面里「保留经过音」） | 0.479 | 0.676 | 0.736 |

YourMT3+ 按固定长度切段，同一句落在段里的位置不同，结果会差很多，有时整句漏掉或记成别的乐器。所以开头垫 0、0.5、1、1.5 秒静音各跑一遍，按票数合并（`vocal.vote()`），耗时约为原来的四倍。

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
| **MuScriptor（现在）** | **0.886** | 0.484 |

| 指法：与真人选的弦和品相同的比例（真实音符输入，按段平均） | 伴奏 | 独奏 | 全部 |
|---|---|---|---|
| 每个音取最低品位 | 0.470 | 0.202 | 0.336 |
| **Viterbi（权重在 00–04 号上调）** | **0.693** | **0.495** | **0.594** |

`scripts/check_alphatex.mjs` 用前端同版本的 alphaTab 检查 alphaTex 能否解析。

### 核对

`scripts/eval_check.py` 测 `bapu-check` 指出错处的能力，按小节算（数据集没有小节线，按 2 秒一段）：

| 对象 | 标记的里面真有错 | 真有错的指出多少 | 错得多的（0.8 秒以上）指出多少 |
|---|---|---|---|
| 《耀斑》高潮，没修过的人声 | 85% | 52% | 78% |
| 《耀斑》全曲，没修过的人声 | 90% | 61% | 83% |
| MIR-ST500 16 首，YourMT3+ 的结果 | 85% | 15% | 30% |

拿标准答案去核对，人声有 6%、吉他（GuitarSet）有 12% 的段被误报；GuitarSet 里随机改错一成的音（1–3 个半音），94% 能指出。《耀斑》的标准答案是改过的谱，改时多半参考过同一条 CREPE 曲线，数字会偏高。

所以报出来的多半真有问题，没报的不等于没错。MIR-ST500 上漏报多，是因为和标准答案不一样的地方只有小半能从音高曲线听出来，其余是尾音长短、气声，或者曲线反而支持转写的结果。

### 歌词辅助切分

界面右上角「歌词」里粘贴歌词（纯文本或 LRC，LRC 的时间标签只当行首参考），后端把它强制对齐到主唱分轨，再按字的起点修正旋律：字的起音挪到字起点，跨过字起点的长音在那里切开（同音连唱），同一个字里的颤音、滑音碎片合并，切开的音按 CREPE 重估音高。一字多音（melisma）照样保留：字边界只是“这里很可能有新音符”的倾向。乐谱和卷帘里显示字。手改过的旋律不再修正，只挂字。

对齐用 torchaudio 自带的 MMS_FA（多语种 wav2vec2 CTC 强制对齐，模型约 1.2GB，第一次用时下载）：中文转拼音（pypinyin），日文按整行取汉字读音再转罗马字（pykakasi）。结果缓存在任务目录的 `lyrics_align.json`、`lead_f0.npz`，歌词或主唱分轨变了自动失效。接口：`GET/PUT /api/jobs/{id}/lyrics`。

评测用 [GTSinger](https://huggingface.co/datasets/AaronZ345/GTSinger)（逐字对齐 + 音符标注）的日文、中文各 240 句（`scripts/download_gtsinger.py`，约 0.6GB），`scripts/eval_lyrics.py` 打分。两种音频：清唱原样；清唱混进 MIR-ST500 的伴奏再走 bapu 的分离取主唱。参数按语种两折交叉验证（在另一语种上选），COnP：

| 条件 | 转写 | 不用歌词 | 不用歌词 + 整体平移 | **自动对齐的字边界** | 标注的字边界（上限） |
|---|---|---|---|---|---|
| 清唱 · 中文 | SOME | 0.131 | 0.306 | **0.513** | 0.522 |
| 清唱 · 日文 | SOME | 0.252 | 0.335 | **0.405** | 0.492 |
| 清唱 · 中文 | YourMT3+ | 0.152 | 0.306 | **0.464** | 0.539 |
| 清唱 · 日文 | YourMT3+ | 0.286 | 0.313 | **0.400** | 0.478 |
| 混音分离 · 中文 | SOME | 0.116 | 0.280 | **0.457** | 0.529 |
| 混音分离 · 日文 | SOME | 0.171 | 0.238 | **0.293** | 0.360 |
| 混音分离 · 中文 | YourMT3+ | 0.138 | 0.270 | **0.407** | 0.480 |
| 混音分离 · 日文 | YourMT3+ | 0.209 | 0.227 | **0.285** | 0.350 |

GTSinger 的音符起点标在字头辅音上，模型的起音多在元音上，有几十毫秒的整体延迟；“整体平移”一列是只校准这段延迟的对照，歌词的作用要和它比。提升主要来自“字的起音挪到字起点”，“在字起点切开”有小幅帮助，碎片合并几乎不变；“扔掉没有字的地方的音”在这些数据上量不出来（没有和声、混响残留），默认关。对齐器的字起点比标注平均晚约 40ms，|误差| 中位数清唱 40ms、混音分离后日文 60ms。

局限：GTSinger 是录音棚清唱，混音条件里的伴奏和人声不同调、没有和声，比真实歌曲容易；音符的起点标注和字边界是同一套标注，“挪到字起点”在这里格外占便宜。对八度错误和分离错误没有帮助。歌词和实际唱的对不上（漏了重复段落等）时，对齐会出错并带偏修正。

已知的弱点：

- 速度倍数：慢歌常被判成两倍速，界面上点「÷2」修正。
- 小节线偶尔整体错开半小节，用「小节线 ‹ ›」挪一拍或两拍。
- 关系大小调（如 C 大调 / A 小调）有时判反，不影响简谱的「1=」和五线谱调号。
- 钢琴、其他声部是复音转写直接量化到十六分网格，没有分声部，读起来比人声和贝斯乱。
- 拍号只支持 x/4，6/8 等复合拍子会被当成 3/4 或 2/4。
- 六线谱只按标准调弦、不加变调夹，没有推弦、滑音等技巧记号；GuitarSet 是木吉他独奏，混音里的失真电吉他没有评测。
- 分轨模型和 MuScriptor 对「哪些是吉他」可能判断不一致：钢琴为主的歌，吉他轨里会混进钢琴，六线谱会出现钢琴式的和弦排法。
