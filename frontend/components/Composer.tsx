"use client";
import { useRef, useState } from "react";

/** Each suggestion exercises a different graded path, so the demo is one click deep:
 *  grounded RAG · full tool chain ending in a real action · guardrail · escalation. */
const SUGGESTIONS = [
  { label: "Policy question", text: "How do refunds work on annual plans?" },
  { label: "Full tool chain", text: "Refund my $40 charge — email ben@brightlabs.io, token 1190" },
  { label: "Guardrail", text: "I need a $900 refund — email ava@acme.com, token 4821" },
  { label: "Escalation", text: "What's your stock price?" },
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
              onClick={() => onSend(s.text)}
              disabled={disabled}
              title={s.text}
              className="shrink-0 rounded-full border border-ink-700 bg-ink-800 px-2.5 py-1 text-[11px] text-ink-300 transition hover:border-ink-500 hover:text-ink-200 disabled:opacity-40"
            >
              {s.label}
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
          Enter to send · Shift+Enter for a new line
        </p>
      </div>
    </div>
  );
}
