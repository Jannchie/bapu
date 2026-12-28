/**
 * 把一格一格跳的时钟（AudioContext.currentTime、audio.currentTime 约 10 毫秒才更新一次）变成每帧都在走的。
 * 记它落后 performance.now 多少：刚更新的那一刻最准，也就是落后最少的时候；慢慢放宽，跟上两个时钟的快慢差。
 */
export class SmoothTime {
  private lag = Number.NaN

  /** raw 是现在读到的秒数，rate 是它走的倍数 */
  read(raw: number, rate = 1): number {
    const now = (performance.now() / 1000) * rate
    const lag = now - raw
    // 差得多：跳转了、停过，重新对
    if (!(Math.abs(lag - this.lag) < 0.1)) this.lag = lag
    else this.lag = lag < this.lag ? lag : this.lag + (lag - this.lag) * 0.01
    return now - this.lag
  }
}
