export interface PlatformFieldSummary {
  key: string
  label: string
  core: boolean
  creator_url: string
  work_fields: string[]
  daily_fields: string[]
  accounts_count: number
  followers_total: number
  last_synced_at: string | null
  works_count: number
  views_covered: number
  total_views: number
  total_likes: number
  total_comments: number
  total_shares: number
  total_favorites: number
  avg_full_play_rate: number | null
  avg_play_time_sec: number | null
  avg_bounce_rate_5s?: number | null
  avg_completion_rate_5s?: number | null
  avg_cover_ctr?: number | null
  total_coins: number
  total_danmaku: number
  total_work_follows: number | null
  daily_rows: number
  daily_views: number | null
  net_followers: number | null
  latest_stat_date: string | null
  analytics_videos_count: number
  analytics_plays_covered: number
}

export interface OfficialOverviewData {
  workspace_id: string
  days: number
  platform: string | null
  creator_center: {
    accounts_count: number
    followers_total: number
    followers_known_accounts: number
    works_count: number
    total_views: number
    total_likes: number
    total_comments: number
    total_shares: number
    total_favorites: number
    views_covered: number
    full_play_covered: number
    avg_time_covered: number
    bounce_5s_covered?: number
    ctr_covered?: number
    avg_full_play_rate?: number | null
    avg_bounce_rate_5s?: number | null
    avg_play_time_sec?: number | null
    avg_cover_ctr?: number | null
    coin_covered: number
    follow_covered: number
    last_updated: string | null
    daily_rows: number
    daily_days: number
    daily_views: number | null
    daily_likes: number | null
    daily_comments: number | null
    daily_shares: number | null
    daily_favorites: number | null
    net_followers: number | null
    new_followers: number | null
    profile_visits: number | null
    latest_stat_date: string | null
  }
  tikhub_hub: {
    configured: boolean
    platforms: string[]
    snapshot_count: number
    item_count: number
    last_success: string | null
  }
  platforms: PlatformFieldSummary[]
}

export interface CreatorAccountItem {
  id: number
  platform: string
  platform_label: string
  public_account_id: string
  account_name: string
  source_page: string | null
  followers_total: number | null
  last_synced_at: string | null
  last_window_label: string | null
  collector_version: string | null
  works_count: number
  daily_count: number
  views_covered?: number
  total_views: number | null
  total_interactions: number
}

export interface DailyTelemetryPoint {
  statDate: string
  views: number | null
  likes: number | null
  comments: number | null
  shares: number | null
  favorites: number | null
  followersTotal: number | null
  netFollowers: number | null
  newFollowers: number | null
  unfollows: number | null
  profileVisits: number | null
  publishedCount: number | null
  recommendations: number | null
  coinCount: number | null
  danmakuCount: number | null
  accountsReporting: number
}

export interface CreatorWorkItem {
  id: number
  platform: string
  platformLabel: string
  publicAccountId: string
  accountName: string
  workId: string
  title: string
  workUrl: string | null
  coverUrl: string | null
  duration: number | null
  publishedAt: string | null
  publishStatus: string | null
  visibility: string | null
  views: number | null
  likes: number | null
  comments: number | null
  shares: number | null
  favorites: number | null
  interactions: number
  fullPlayRate: number | null
  avgPlayTimeSec: number | null
  bounceRate5s?: number | null
  completionRate5s?: number | null
  bounceRate2s?: number | null
  coverCtr?: number | null
  followCount: number | null
  coinCount: number | null
  danmakuCount: number | null
  exposureCount: number | null
  extraMetrics: Record<string, unknown>
  updatedAt: string
}

export interface CreatorWorkDetail extends CreatorWorkItem {
  engagementRate: number | null
  followRate: number | null
  benchmarks: {
    sampleSize: number
    viewsSampleSize?: number
    avgViews: number | null
    avgFullPlayRate: number | null
    avgBounceRate5s: number | null
    avgPlayTimeSec: number | null
    avgCoverCtr: number | null
  }
}

export interface CollectorRunItem {
  id: number
  run_id: string
  platform: string
  platform_label: string
  public_account_id: string
  account_name: string
  window_label: string | null
  collector_version: string | null
  source_type: string | null
  works_total: number
  works_inserted: number
  works_updated: number
  daily_total: number
  daily_inserted: number
  daily_updated: number
  synced_analytics: number
  started_at: string | null
  finished_at: string
  status: string
}

export interface CollectorConfigData {
  workspace_id: string
  key_label: string
  collector_key: string
  masked_key: string
  source: string
  updated_at: string
  ingest_path: string
  compat_ingest_path: string
  compat_health_path: string
  extension_available: boolean
  counts: {
    accounts: number
    works: number
    daily: number
    runs: number
  }
  platforms: Array<{
    key: string
    label: string
    core: boolean
    creator_url: string
    work_fields: string[]
    daily_fields: string[]
  }>
}

export const CREATOR_PLATFORM_ICONS: Record<string, string> = {
  douyin: "/douYin.svg",
  xiaohongshu: "/xiaoHongShu.svg",
  bilibili: "/bilibili.svg",
  channels: "/shiPingHao.svg",
  weibo: "/weibo.svg",
  wechat: "/wechatMp.svg",
}

export function formatCompact(value: number | null | undefined): string {
  if (typeof value !== "number" || !Number.isFinite(value)) return "—"
  const abs = Math.abs(value)
  if (abs >= 100000000) return `${(value / 100000000).toFixed(2)}亿`
  if (abs >= 10000) return `${(value / 10000).toFixed(1)}w`
  return Math.round(value).toLocaleString()
}

export function formatExact(value: number | null | undefined): string {
  if (typeof value !== "number" || !Number.isFinite(value)) return "—"
  return Math.round(value).toLocaleString()
}

export function formatWithUnit(value: number | null | undefined, unit: string): string {
  return typeof value === "number" && Number.isFinite(value) ? `${value}${unit}` : "—"
}

export function formatIncrease(value: number | null | undefined): string {
  if (typeof value !== "number" || !Number.isFinite(value)) return "—"
  return `${value > 0 ? "+" : ""}${formatExact(value)}`
}
