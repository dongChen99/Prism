"use client"

import { useState } from "react"
import { useQuery } from "@tanstack/react-query"
import { Loader2 } from "lucide-react"

import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent,
  AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from "@/components/ui/alert-dialog"
import { useToast } from "@/components/ui/use-toast"
import type { Account } from "@/lib/mock-data"

type Note = { id: string; title: string; published_at: string }
type NoteList = { notes: Note[]; deleted: boolean }

async function requestNotes(accountId: string, target?: Note, signal?: AbortSignal): Promise<NoteList> {
  const action = target ? "delete_xiaohongshu_note" : "list_xiaohongshu_notes"
  const response = await fetch(`/api/v1/tool-catalog/${action}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    signal,
    body: JSON.stringify({
      account_id: accountId,
      ...(target && { note_id: target.id, title: target.title, confirm: true }),
    }),
  })
  const body = await response.json().catch(() => null)
  if (!response.ok || !body?.result?.success || !Array.isArray(body.result.notes) || (target && !body.result.deleted)) {
    const detail = String(body?.detail ?? "").match(/NoteError: ([^"]+)/)?.[1]
    throw new Error(detail || (target ? "删除结果待核实，请刷新列表。" : "读取笔记失败，请检查账号或本机工作模式。"))
  }
  return body.result
}

export function XiaohongshuNotes({ account, onClose }: { account: Account; onClose: () => void }) {
  const { toast } = useToast()
  const [target, setTarget] = useState<Note | null>(null)
  const [deleting, setDeleting] = useState(false)
  const [failure, setFailure] = useState("")
  const { data, isFetching, error, refetch } = useQuery({
    queryKey: ["recent-xiaohongshu-notes", account.id],
    queryFn: ({ signal }) => requestNotes(account.id, undefined, signal),
    retry: false,
    refetchOnWindowFocus: false,
    gcTime: 0,
  })

  async function remove() {
    if (!target || deleting) return
    setDeleting(true)
    setTarget(null)
    try {
      await requestNotes(account.id, target)
      toast({ title: "已从小红书删除", description: target.title })
      await refetch()
    } catch (err) {
      setFailure(err instanceof Error ? err.message : "删除结果待核实，请刷新列表。")
    } finally {
      setDeleting(false)
    }
  }

  return (
    <Dialog open onOpenChange={open => { if (!open && !deleting) onClose() }}>
      <DialogContent className="max-w-xl">
        <DialogHeader>
          <DialogTitle>近期小红书笔记</DialogTitle>
          <DialogDescription>{account.name} · 在线列表</DialogDescription>
        </DialogHeader>
        {(isFetching || deleting) && (
          <div className="flex items-center gap-2 py-4 text-sm" role="status">
            <Loader2 className="h-4 w-4 animate-spin" />{deleting ? "正在删除并核对结果…" : "正在读取小红书笔记…"}
          </div>
        )}
        {(failure || error) && <p role="alert" className="text-sm text-destructive">{failure || error?.message}</p>}
        {!isFetching && !deleting && !error && !failure && data && (
          <div className="max-h-[52vh] divide-y overflow-y-auto">
            {data.notes.length === 0 && <p className="py-4 text-sm text-muted-foreground">暂时没有笔记</p>}
            {data.notes.map(note => (
              <div key={note.id} className="flex items-center justify-between gap-4 py-3">
                <div className="min-w-0">
                  <p className="break-words text-sm">{note.title || "无标题"}</p>
                  <p className="text-xs text-muted-foreground">{note.published_at}</p>
                </div>
                <Button variant="outline" size="sm" disabled={!note.title} onClick={() => setTarget(note)}>
                  删除线上笔记
                </Button>
              </div>
            ))}
          </div>
        )}
        <Button variant="secondary" disabled={isFetching || deleting} onClick={() => { setFailure(""); void refetch() }}>
          刷新列表
        </Button>
        <AlertDialog open={!!target} onOpenChange={open => { if (!open) setTarget(null) }}>
          <AlertDialogContent>
            <AlertDialogHeader>
              <AlertDialogTitle>确认从小红书删除这篇笔记？</AlertDialogTitle>
              <AlertDialogDescription>
                {account.name} · {target?.published_at} · 《{target?.title}》。此操作会删除线上原文，本地素材和预设会保留。
              </AlertDialogDescription>
            </AlertDialogHeader>
            <AlertDialogFooter>
              <AlertDialogCancel>取消</AlertDialogCancel>
              <AlertDialogAction onClick={remove}>确认删除线上笔记</AlertDialogAction>
            </AlertDialogFooter>
          </AlertDialogContent>
        </AlertDialog>
      </DialogContent>
    </Dialog>
  )
}
