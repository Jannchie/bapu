import * as alphaTab from '@coderline/alphatab'
import { ref, watch } from 'vue'
import { scheme } from './scheme'

/** 乐谱的样子：谱纸、墨色、字体、缩放。扒出来的谱（ScoreView）和打开的 Guitar Pro 文件（GpView）共用 */

alphaTab.Logger.logLevel = alphaTab.LogLevel.None

/** alphaTab 没有开关的几处画法，在渲染器建出来时改。staffId 不给就是每种谱 */
function onRenderer<T>(staffId: string | null, tweak: (renderer: T) => void) {
  type Factory = { staffId: string; create(...args: unknown[]): T }
  for (const factory of (alphaTab.Environment as unknown as { defaultRenderers: Factory[] }).defaultRenderers) {
    if (staffId && factory.staffId !== staffId) continue
    const create = factory.create
    factory.create = (...args) => {
      const renderer = create.apply(factory, args)
      tweak(renderer)
      return renderer
    }
  }
}

/**
 * 简谱和别的谱（五线、六线）叠在一起时 alphaTab 只让排在最前的那种谱画小节线，简谱优先级最低，就一条小节线都没有。
 * 照父类（LineBarRenderer）那样在每小节末尾画
 */
onRenderer<{ createPostBeatGlyphs(): void }>('numbered', renderer => {
  const parent = Object.getPrototypeOf(Object.getPrototypeOf(renderer)) as typeof renderer
  renderer.createPostBeatGlyphs = parent.createPostBeatGlyphs
})

/**
 * 带滑音的装饰音离主音太近，alphaTab 画的滑音线终点会落到起点左边，看起来方向是反的。
 * 给这种装饰音右边多留一截。各种谱共用一套横向间距，所以每种渲染器都要改
 */
type BeatContainer = { beat?: alphaTab.model.Beat; postBeatStretch: number }
onRenderer<{ addBeatGlyph?(container: BeatContainer): void }>(null, renderer => {
  const { Legato, Shift } = alphaTab.model.SlideOutType
  const add = renderer.addBeatGlyph
  if (!add) return
  renderer.addBeatGlyph = container => {
    const beat = container.beat
    if (beat?.graceType && beat.notes.some(n => n.slideOutType === Legato || n.slideOutType === Shift)) {
      const proto = Object.getPrototypeOf(container)
      Object.defineProperty(container, 'postBeatStretch', { get: () => Reflect.get(proto, 'postBeatStretch', container) + 9 })
    }
    add.call(renderer, container)
  }
})

/**
 * 六线谱上被延音线连过去的数字不显示，弧线就悬在下一个数字跟前，看着像跨弦的连奏。
 * 和五线谱叠着时 alphaTab 本来就不在六线谱上画延音线，简谱它没算进去，这里补上：有简谱时延音从简谱读。
 * 击弦、勾弦、滑音的弧线不受影响
 */
onRenderer<{ bar: alphaTab.model.Bar }>('tab', renderer => {
  const proto = Object.getPrototypeOf(renderer)
  Object.defineProperty(renderer, 'showTiedNotes', {
    get: () => !renderer.bar.staff.showNumbered && Reflect.get(proto, 'showTiedNotes', renderer),
  })
})

export type Form = 'score' | 'tabs' | 'numbered'
export const FORMS: { value: Form; label: string }[] = [
  { value: 'score', label: '五线' },
  { value: 'tabs', label: '六线' },
  { value: 'numbered', label: '简谱' },
]
export const DEFAULT_FORMS: Form[] = ['numbered', 'tabs']

/** 多选切换，至少留一个 */
export function toggle<T>(list: T[], v: T): T[] {
  if (!list.includes(v)) return [...list, v]
  return list.length > 1 ? list.filter(x => x !== v) : list
}

/** 一条谱表画哪几种谱。选的几种都画不了（没有弦的轨只选了六线）就画五线谱 */
export function showForms(staff: alphaTab.model.Staff, forms: Form[]) {
  staff.showTablature = staff.isStringed && forms.includes('tabs')
  staff.showNumbered = !staff.isPercussion && forms.includes('numbered')
  staff.showStandardNotation = forms.includes('score') || (!staff.showTablature && !staff.showNumbered)
  staff.showSlash = false
}

/** 六线谱和五线谱或简谱叠着看：节奏从那两种谱读，六线谱上不画符干、符尾；只看六线谱时保留（Automatic 只认五线谱） */
export const rhythmElsewhere = (forms: Form[]) => forms.some(f => f !== 'tabs')
export const rhythmMode = (forms: Form[]) =>
  rhythmElsewhere(forms) ? alphaTab.TabRhythmMode.Hidden : alphaTab.TabRhythmMode.Automatic

/**
 * 谱面按印刷谱画：一张 A4 纸，谱线、小节线用实线，次要的字（小节号）用灰。
 * 夜间模式是一张深色的纸、浅色的墨。纸的底色在样式里（style.css 的 .score-paper），两边要对上。
 */
export type Paper = 'light' | 'dark'
export const INK: Record<Paper, { staff: string; main: string; faint: string; label: string }> = {
  light: { staff: '#1c1c1c', main: '#111111', faint: '#6b6b6b', label: '#333333' },
  dark: { staff: '#a9a9ad', main: '#e9e9ec', faint: '#8d8d93', label: '#c4c4c8' },
}

export function colors(paper: Paper) {
  const ink = INK[paper]
  return {
    staffLineColor: ink.staff,
    barSeparatorColor: ink.staff,
    barNumberColor: ink.faint,
    mainGlyphColor: ink.main,
    secondaryGlyphColor: ink.faint,
    scoreInfoColor: ink.main,
  }
}

export const paper = (): Paper => (scheme.value === 'dark' ? 'dark' : 'light')

/** 换了深浅色：新颜色写进设置，调用方再 updateSettings、重画 */
export function recolor(settings: alphaTab.Settings) {
  const resources = settings.display.resources
  for (const [key, value] of Object.entries(colors(paper())) as [keyof ReturnType<typeof colors>, string][])
    resources[key] = alphaTab.model.Color.fromJson(value)!
}

/** 导出并下载 Guitar Pro 文件 */
export function saveGp(score: alphaTab.model.Score, settings: alphaTab.Settings | undefined, name: string) {
  const bytes = new alphaTab.exporter.Gp7Exporter().export(score, settings)
  const url = URL.createObjectURL(new Blob([bytes as BlobPart], { type: 'application/octet-stream' }))
  const link = document.createElement('a')
  link.href = url
  link.download = `${name}.gp`
  link.click()
  URL.revokeObjectURL(url)
}

/** 衬线字：西文用数字等高的 Times（Georgia 是旧式数字，简谱的 0 像 o、7 往下沉），中日文落到宋体 / 明朝 */
const SERIF = '"Times New Roman", Times, "Noto Serif CJK SC", "Source Han Serif SC", "Songti SC", "Yu Mincho", SimSun, serif'

/**
 * 谱面上的字用印刷谱的衬线体：标题居中大字，和弦名加粗（扒谱最常看的东西），小节号斜体小字。
 * 六线谱的品格数字按惯例用无衬线体。
 */
export function fonts() {
  const E = alphaTab.NotationElement
  return {
    elementFonts: new Map([
      [E.ScoreTitle, `30px ${SERIF}`],
      [E.EffectTempo, `bold 13px ${SERIF}`],
      [E.EffectChordNames, `bold 14px ${SERIF}`],
      [E.TrackNames, `13px ${SERIF}`],
      [E.BarNumber, `italic 11px ${SERIF}`],
      [E.EffectLyrics, `14px ${SERIF}`],
      [E.EffectNumberedNotationKeySignature, `bold 14px ${SERIF}`],
    ]),
    numberedNotationFont: `17px ${SERIF}`,
    tablatureFont: '12px Arial, sans-serif',
  }
}

/** A4 纸宽 210mm，CSS 里 1mm = 96/25.4px */
export const A4_WIDTH = (210 * 96) / 25.4

/** 纸最多放大到 A4 的几倍（和 style.css 里 .score-paper 的最大宽度对上） */
const MAX_ZOOM = 1.35

/** 谱纸的宽度：A4 最多放大到 MAX_ZOOM 倍；铺满不设上限 */
export const PAPER_WIDTHS = [
  { value: 'a4', label: 'A4' },
  { value: 'full', label: '铺满' },
] as const
export type PaperWidth = (typeof PAPER_WIDTHS)[number]['value']
/** 音符大小，相对自动算出的大小的百分比 */
export const NOTE_SIZES = [70, 80, 90, 100, 110, 120, 130, 140, 150, 160]

/** 两种谱面共用，跨曲子记住 */
export const paperWidth = ref<PaperWidth>(localStorage.getItem('bapu.paperWidth') === 'full' ? 'full' : 'a4')
const savedSize = Number(localStorage.getItem('bapu.noteSize'))
export const noteSize = ref(NOTE_SIZES.includes(savedSize) ? savedSize : 100)
watch(paperWidth, v => localStorage.setItem('bapu.paperWidth', v))
watch(noteSize, v => localStorage.setItem('bapu.noteSize', String(v)))

/** 容器比放大到头的 A4 还宽，选铺满才有区别 */
export const paperRoom = (host?: HTMLElement | null) => !!host && host.clientWidth > A4_WIDTH * MAX_ZOOM + 1

/** Use smaller margins on phones. */
const NARROW = 520

/**
 * 缩放和页边跟着纸的宽度走。屏幕上按 96dpi 画的 A4 比真纸看着小，所以窗口放得下时把整张纸按比例放大：
 * 字号、页边一起放大，换算成谱面单位的可用宽度不变，每行几个小节也不变，就是一张放大了的 A4。
 * 比例取 0.05 一档，拖窗口时不用每个像素都重排。窄屏上纸比 A4 窄，页边收窄，不然一行只放得下一个小节。
 * 纸「铺满」时可以比放大到头的 A4 还宽，字号不再变大，多出的宽度用来多放小节。这里不含用户选的音符大小（noteSize）
 */
export function sizing(width: number): [scale: number, padX: number, padY: number] {
  if (width < NARROW) return [0.85, 12, 16]
  if (width < A4_WIDTH - 8) return [0.95, 28, 28]
  const zoom = Math.floor(Math.min(width / A4_WIDTH, MAX_ZOOM) * 20) / 20
  return [zoom, Math.round(57 * zoom), Math.round(57 * zoom)]
}
