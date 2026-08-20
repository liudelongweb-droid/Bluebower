/**
 * 登录回跳。§9.4。
 *
 * 服务端把会话 token 放在 **fragment** 里（`#token=…&expires_in=…`）而不是 query：
 * fragment 不会被浏览器发给任何服务端，也不进 Referer 与访问日志。收下之后立刻
 * `replaceState` 抹掉，免得留在浏览器历史里。
 *
 * 这个组件只在 `/auth/callback` 挂载，**必须在登录门之外**渲染 —— 它正是那个
 * 把人从「没登录」变成「登录了」的地方。
 */

import { useEffect, useState } from "react";
import { useAppNavigate } from "../../lib/navigation";
import { saveSession } from "../../lib/session";

export function AuthCallback() {
  const navigate = useAppNavigate();
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const params = new URLSearchParams(window.location.hash.slice(1));
    const token = params.get("token");
    const expiresIn = Number(params.get("expires_in"));

    if (!token || !Number.isFinite(expiresIn) || expiresIn <= 0) {
      // 直接访问这个地址、或回跳被截断。说清楚，而不是白屏。
      setError("This page only works as the landing spot after signing in.");
      return;
    }

    saveSession(token, expiresIn);
    window.history.replaceState(null, "", window.location.pathname);
    navigate("/");
  }, [navigate]);

  return (
    <div className="mx-auto flex min-h-[40vh] max-w-md flex-col justify-center px-6 text-[14px]">
      {error ? (
        <>
          <p className="text-ink-soft">{error}</p>
          <a href="/" className="mt-3 text-accent underline">
            Back to the board
          </a>
        </>
      ) : (
        <p className="text-ink-soft">Signing you in…</p>
      )}
    </div>
  );
}
