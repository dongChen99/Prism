import { TaskVerifications } from "@/components/publish/task-verifications"

export default function PublishVerificationPage() {
  return (
    <main className="mx-auto max-w-2xl space-y-5 px-5 py-10">
      <h1 className="text-2xl font-semibold">发布身份验证</h1>
      <p className="text-sm text-muted-foreground">
        核对平台和账号，只填写本次发布收到的短信验证码。无需把验证码发给任何人。
      </p>
      <TaskVerifications showEmpty />
    </main>
  )
}
