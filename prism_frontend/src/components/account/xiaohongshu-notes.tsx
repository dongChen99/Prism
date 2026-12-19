"use client"

import { useQuery } from "@tanstack/react-query"
import { Loader2 } from "lucide-react"

import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import type { Account } from "@/lib/mock-data"

type Note = { id: string; title: string; published_at: string }

async function requestNotes(accountId: string, signal: AbortSignal): Promise<Note[]> {
  const response = await fetch("/api/v1/tool-catalog/list_xiaohongshu_notes", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    signal,
    body: JSON.stringify({ account_id: accountId }),
  })
  const body = await response.json().catch(() => null)
  if (!response.ok || !body?.result?.success || !Array.isArray(body.result.notes)) {
    const detail = String(body?.detail ?? "").match(/NoteError: ([^"]+)/)?.[1]
    throw new Error(detail || "读取笔记失败，请检查账号或本机工作模式。")
  }
  return body.result.notes
}

export function XiaohongshuNotes({ account, onClose }: { account: Account; onClose: () => void }) {
  const { data: notes, isFetching, error, refetch } = useQuery({
    queryKey: ["recent-xiaohongshu-notes", account.id],
    queryFn: ({ signal }) => requestNotes(account.id, signal),
    enabled: false,
    retry: false,
    gcTime: 0,
  })

  return (
    <Dialog open onOpenChange={open => { if (!open) onClose() }}>
      <DialogContent className="max-w-xl">
        <DialogHeader>
          <DialogTitle>近期小红书笔记</DialogTitle>
          <DialogDescription>
            {account.name} · 只读查看。点击读取会通过自动化浏览器访问小红书创作中心，可能触发账号预警。
          </DialogDescription>
        </DialogHeader>
        {error && <p role="alert" className="text-sm text-destructive">{error.message}</p>}
        {notes && (
          <div className="max-h-[52vh] divide-y overflow-y-auto">
            {notes.length === 0 && <p className="py-4 text-sm text-muted-foreground">暂时没有笔记</p>}
            {notes.map(note => (
              <div key={note.id} className="py-3">
                <p className="break-words text-sm">{note.title || "无标题"}</p>
                <p className="text-xs text-muted-foreground">{note.published_at}</p>
              </div>
            ))}
          </div>
        )}
        <Button variant="secondary" disabled={isFetching} onClick={() => void refetch()}>
          {isFetching && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
          {isFetching ? "正在读取…" : "读取线上笔记"}
        </Button>
      </DialogContent>
    </Dialog>
  )
}
