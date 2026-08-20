/**
 * 登录页。§9.4。
 *
 * 这里**不做任何 OAuth 逻辑** —— 只是把浏览器送去 `/api/auth/google/start`。
 * 换码要用 client secret，只能在服务端发生；前端拿到的是那一步之后的会话 token。
 */

import { config } from "../../config";
import { signInUrl } from "../../lib/session";

export function SignIn({ reason }: { reason?: string }) {
  return (
    <div className="mx-auto flex min-h-[60vh] max-w-md flex-col justify-center px-6">
      <h1 className="text-[22px] font-semibold tracking-[-0.01em]">
        Blue<span className="text-accent">Bower</span>
      </h1>
      <p className="mt-3 text-[14px] leading-relaxed text-ink-soft">
        Your scores are yours. Sign in so the board shows the listings you saved, ranked
        against your own budget and criteria.
      </p>

      {reason ? (
        <p className="mt-4 rounded-xl bg-black/5 px-4 py-3 text-[13px] text-ink-soft">{reason}</p>
      ) : null}

      <a
        href={signInUrl(config.apiBaseUrl)}
        className="mt-6 inline-flex items-center justify-center rounded-full bg-ink px-5 py-2.5
                   text-[14px] font-medium text-white transition-all duration-300 ease-fluid
                   hover:opacity-90"
      >
        Sign in with Google
      </a>

      <p className="mt-4 text-[12px] leading-relaxed text-ink-soft">
        The browser extension signs in through the same account, so anything you save while
        browsing lands here.
      </p>
    </div>
  );
}
