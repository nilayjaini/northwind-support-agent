"use client";
import { useRef, useState } from "react";

/** Demo shortcuts. Each exercises a different graded path — grounded RAG, the full
 *  tool chain ending in a real action, a guardrail, and escalation — so a reviewer can
 *  see all four without typing. They are ordinary messages: the agent accepts any
 *  free-text question; these are one click instead of twenty words. */
const SUGGESTIONS = [
  { kind: "RAG", text: "How do refunds work on annual plans?" },
  { kind: "Tools", text: "Refund my $40 charge — email ben@brightlabs.io, token 1190" },
  { kind: "Guardrail", text: "I need a $900 refund — email ava@acme.com, token 4821" },
  { kind: "Escalate", text: "What's your stock price?" },
];

export function Composer({
  onSend,
  disabled,
}: {
  onSend: (text: string) => void;
  disabled: boolean;
}) {
  const [value, setValue] = useState("");
  const taRef = useRef<HTMLTextAreaElement>(null);

  const submit = () => {
    if (!value.trim() || disabled) return;
    onSend(value);
    setValue("");
    if (taRef.current) taRef.current.style.height = "auto";
  };

  /** Grow the textarea with its content, up to a cap. */
  const autosize = (el: HTMLTextAreaElement) => {
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 160)}px`;
  };

  return (
    <div className="shrink-0 border-t border-ink-700 bg-ink-900/80 px-4 py-3 backdrop-blur">
      <div className="mx-auto w-full max-w-3xl">
        {/* Scrolls horizontally on narrow screens instead of wrapping to three rows. */}
        <div className="mb-2 flex gap-1.5 overflow-x-auto pb-0.5 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
          {SUGGESTIONS.map((s) => (
            <button
              key={s.text}
              // Loads the question into the box rather than firing it, so you can see
              // and edit what you're about to ask.
              onClick={() => {
                setValue(s.text);
                requestAnimationFrame(() => {
                  const el = taRef.current;
                  if (!el) return;
                  el.focus();
                  autosize(el);
                });
              }}
              disabled={disabled}
              title={`Load into the message box: "${s.text}"`}
              className="flex shrink-0 items-center gap-1.5 rounded-full border border-ink-700 bg-ink-800 py-1 pl-1.5 pr-2.5 text-[11px] text-ink-300 transition hover:border-ink-500 hover:text-ink-200 disabled:opacity-40"
            >
              <span className="rounded-full bg-ink-700 px-1.5 py-0.5 text-[9px] uppercase tracking-wide text-ink-400">
                {s.kind}
              </span>
              <span className="max-w-[17rem] truncate">{s.text}</span>
            </button>
          ))}
        </div>

        <div className="flex items-end gap-2">
          <textarea
            ref={taRef}
            value={value}
            onChange={(e) => {
              setValue(e.target.value);
              autosize(e.target);
            }}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                submit();
              }
            }}
            rows={1}
            placeholder="Ask a support question…"
            className="max-h-40 min-h-[42px] flex-1 resize-none rounded-xl border border-ink-700 bg-ink-800 px-3 py-2.5 text-sm leading-relaxed text-ink-100 placeholder-ink-400 outline-none transition focus:border-accent"
          />
          <button
            onClick={submit}
            disabled={disabled || !value.trim()}
            className="shrink-0 rounded-xl bg-accent px-4 py-2.5 text-sm font-medium text-white transition hover:bg-accent-soft disabled:opacity-40"
          >
            Send
          </button>
        </div>
        <p className="mt-1.5 text-center text-[10px] text-ink-500">
          Enter to send · Shift+Enter for a new line · ask anything — the examples are
          only shortcuts
        </p>
      </div>
    </div>
  );
}
