import {
  formatCompact,
  formatExact,
  formatIncrease,
  formatWithUnit,
  type CreatorWorkDetail,
  type CreatorWorkItem,
} from "../types"

export function WorkViews({ work, compact = false }: { work: CreatorWorkItem; compact?: boolean }) {
  if (work.platform === "douyin" && work.extraMetrics?.viewsStatus === "private_zero_unverified") {
    return (
      <span
        className="whitespace-nowrap text-amber-600 dark:text-amber-300"
        title="抖音对这条仅自己可见的作品返回了零播放，实际播放量待核实。"
      >
        待核实
      </span>
    )
  }
  const viewCount = compact ? formatCompact(work.views) : formatExact(work.views)
  if (work.platform === "douyin" && work.extraMetrics?.viewsStatus === "historical_positive") {
    return (
      <span title="抖音本次返回零播放，保留上次采集到的有效播放量。">
        {viewCount}<span className="ml-1 text-[10px] text-muted-foreground">历史</span>
      </span>
    )
  }
  return viewCount
}

export function noteMetrics(work: CreatorWorkItem | CreatorWorkDetail, compact = false) {
  const detail = "benchmarks" in work ? work : null
  const benchmarks = detail?.benchmarks
  return [
    { label: "曝光量", value: compact ? formatCompact(work.exposureCount) : formatExact(work.exposureCount) },
    {
      label: "封面点击率",
      value: formatWithUnit(work.coverCtr, "%"),
      sub: benchmarks?.avgCoverCtr != null ? `平台均值 ${benchmarks.avgCoverCtr}%` : undefined,
    },
    {
      label: "平均观看时长",
      value: formatWithUnit(work.avgPlayTimeSec, "秒"),
      sub: benchmarks?.avgPlayTimeSec != null ? `平台均值 ${benchmarks.avgPlayTimeSec}秒` : undefined,
    },
    {
      label: "作品涨粉",
      value: formatIncrease(work.followCount),
      sub: detail?.followRate != null ? `转粉率 ${detail.followRate}%` : undefined,
    },
  ]
}
