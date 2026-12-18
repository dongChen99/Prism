"use client"

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card"

type LocalMode = "verification" | "work"
type LocalModeStatus = { available: boolean; mode: LocalMode }

const endpoint = "/api/v1/system/local-mode"
const queryKey = ["local-mode"]

async function requestMode(options?: RequestInit): Promise<LocalModeStatus> {
  const response = await fetch(endpoint, { cache: "no-store", ...options })
  if (!response.ok) throw new Error("无法读取或保存本机模式。请稍后重试。")
  return response.json()
}

export function LocalModeCard() {
  const queryClient = useQueryClient()
  const status = useQuery({ queryKey, queryFn: () => requestMode(), retry: false })
  const save = useMutation({
    mutationFn: (mode: LocalMode) => requestMode({
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ mode }),
    }),
    onSuccess: (result) => queryClient.setQueryData(queryKey, result),
  })
  if (!status.data?.available) return null

  const working = status.data.mode === "work"
  return (
    <Card className="border-border/70 bg-card">
      <CardHeader>
        <CardTitle>本机运行模式</CardTitle>
        <CardDescription>
          {working ? "当前为工作模式。可上传素材、保存预设和草稿，也可提交正式发布。"
            : "当前为验证模式。可登录账号、采集数据和使用验证入口。"}
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-3">
        <Button
          type="button"
          variant="outline"
          disabled={save.isPending}
          onClick={() => save.mutate(working ? "verification" : "work")}
        >
          {save.isPending ? "正在切换…" : working ? "切换为验证模式" : "启用工作模式"}
        </Button>
        {save.isError && <p role="alert" className="text-sm text-destructive">{save.error.message}</p>}
      </CardContent>
    </Card>
  )
}
