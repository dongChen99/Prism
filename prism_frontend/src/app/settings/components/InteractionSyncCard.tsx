"use client"

import { useState } from "react"
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { RefreshCw } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card"
import { Input } from "@/components/ui/input"
import { Switch } from "@/components/ui/switch"
import { useToast } from "@/components/ui/use-toast"
import { formatBeijingDateTime } from "@/lib/time"

type SyncPreference = { enabled: boolean; interval_minutes: number }
type SyncSettings = SyncPreference & {
  running: boolean
  last_finished_at: string | null
  next_run_at: string | null
  last_result?: { successful_accounts: number; failed_accounts: number; updated_works: number } | null
}

const settingsEndpoint = "/api/v1/official-data/interaction-sync/settings"
const settingsKey = ["official-data", "interaction-sync", "settings"]
const maxInterval = 1440

async function requestSettings(options: Parameters<typeof fetch>[1]): Promise<SyncSettings> {
  const response = await fetch(settingsEndpoint, { cache: "no-store", ...options })
  const payload = await response.json().catch(() => null)
  if (!response.ok || payload?.success !== true || !payload?.data) {
    const message = typeof payload?.detail === "string" ? payload.detail : "无法读取或保存采集设置"
    throw new Error(message)
  }
  return payload.data
}

export function InteractionSyncCard() {
  const queryClient = useQueryClient()
  const { toast } = useToast()
  const [draft, setDraft] = useState<{ enabled: boolean; interval: string } | null>(null)
  const settings = useQuery({
    queryKey: settingsKey,
    queryFn: ({ signal }) => requestSettings({ signal }),
    refetchInterval: 30_000,
    refetchIntervalInBackground: false,
  })
  const data = settings.data
  const save = useMutation({
    mutationFn: async (preference: SyncPreference) => {
      await queryClient.cancelQueries({ queryKey: settingsKey })
      return requestSettings({
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(preference),
      })
    },
    onSuccess: (saved) => {
      queryClient.setQueryData(settingsKey, saved)
      setDraft(null)
      toast({ title: "自动采集设置已保存" })
    },
    onError: (error) => {
      toast({ title: "保存采集设置失败", description: error.message, variant: "destructive" })
    },
  })

  const enabled = draft?.enabled ?? data?.enabled ?? false
  const interval = draft?.interval ?? (data ? String(data.interval_minutes) : "")
  const minutes = Number(interval)
  const validInterval = Number.isInteger(minutes) && minutes >= 1 && minutes <= maxInterval
  const hasChanges = data != null && (enabled !== data.enabled || minutes !== data.interval_minutes)
  const inputsDisabled = !data || save.isPending
  const lastResult = data?.last_result

  return (
    <Card className="border-border/70 bg-card">
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-foreground">
          <RefreshCw className="h-5 w-5 text-foreground/70" />
          作品互动自动采集
        </CardTitle>
        <CardDescription>
          后台定期更新已登录抖音、小红书账号的作品累计点赞数和评论数。
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        <form
          className="flex flex-wrap items-end gap-4"
          onSubmit={(event) => {
            event.preventDefault()
            if (validInterval && hasChanges && !save.isPending) {
              save.mutate({ enabled, interval_minutes: minutes })
            }
          }}
        >
          <div className="flex items-center gap-3 self-center">
            <label htmlFor="interaction-sync-enabled" className="text-sm font-medium">开启自动采集</label>
            <Switch
              id="interaction-sync-enabled"
              checked={enabled}
              disabled={inputsDisabled}
              onCheckedChange={(checked) => setDraft({ enabled: checked, interval })}
            />
          </div>
          <div className="space-y-1">
            <label htmlFor="interaction-sync-interval" className="text-sm">采集间隔（分钟）</label>
            <Input
              id="interaction-sync-interval"
              type="number"
              min={1}
              max={maxInterval}
              step={1}
              required
              className="w-28"
              disabled={inputsDisabled}
              value={interval}
              onChange={(event) => setDraft({ enabled, interval: event.target.value })}
            />
          </div>
          <Button type="submit" variant="secondary" disabled={inputsDisabled || !hasChanges || !validInterval}>
            {save.isPending ? "保存中…" : "保存采集设置"}
          </Button>
        </form>
        {draft && !validInterval && <p className="text-xs text-destructive">请输入 1 至 {maxInterval} 之间的整数。</p>}
        {settings.isPending && <p className="text-sm text-muted-foreground">正在读取采集设置…</p>}
        {settings.isError && (
          <div className="flex items-center gap-3 text-sm">
            <p role="status" className="text-destructive">读取采集状态失败。</p>
            <Button variant="ghost" size="sm" onClick={() => void settings.refetch()}>重试</Button>
          </div>
        )}
        {data && (
          <dl className="space-y-1 border-t border-border/70 pt-3 text-sm text-muted-foreground">
            <div className="flex flex-wrap gap-x-3">
              <dt>状态</dt>
              <dd>{data.running ? "采集中" : data.enabled ? "已开启" : "已暂停"}</dd>
            </div>
            <div className="flex flex-wrap gap-x-3">
              <dt>最近完成（北京时间）</dt>
              <dd>{data.last_finished_at ? formatBeijingDateTime(data.last_finished_at) : "暂无记录"}</dd>
            </div>
            <div className="flex flex-wrap gap-x-3">
              <dt>下次采集（北京时间）</dt>
              <dd>{data.next_run_at ? formatBeijingDateTime(data.next_run_at) : "—"}</dd>
            </div>
            {lastResult && (
              <div className="flex flex-wrap gap-x-3">
                <dt>上轮结果</dt>
                <dd>
                  {lastResult.successful_accounts} 个账号采集成功，{lastResult.failed_accounts} 个失败，更新 {lastResult.updated_works} 条作品
                </dd>
              </div>
            )}
          </dl>
        )}
      </CardContent>
    </Card>
  )
}
