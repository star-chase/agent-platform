import { useState } from "react";
import { Check, Copy } from "lucide-react";
import { useToast } from "./Toast";

interface CopyButtonProps {
  text: string;
  label?: string;
  toastMessage?: string;
  className?: string;
  compact?: boolean;
}

export function CopyButton({
  text,
  label,
  toastMessage = "已复制到剪贴板",
  className = "",
  compact = false,
}: CopyButtonProps) {
  const [copied, setCopied] = useState(false);
  const toast = useToast();

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      toast.push(toastMessage, "success");
      window.setTimeout(() => setCopied(false), 1600);
    } catch {
      toast.push("复制失败，请手动选中文本", "error");
    }
  };

  return (
    <button
      type="button"
      onClick={(e) => {
        e.stopPropagation();
        void handleCopy();
      }}
      className={`btn-ghost inline-flex items-center gap-1 rounded-md transition ${
        compact ? "p-1" : "px-2 py-1 text-[11px] font-medium"
      } ${className}`}
      title={label || "复制"}
      aria-label={label || "复制"}
    >
      {copied ? (
        <Check className="h-3.5 w-3.5" style={{ color: "var(--success)" }} />
      ) : (
        <Copy className="h-3.5 w-3.5" />
      )}
      {label && !compact && <span>{copied ? "已复制" : label}</span>}
    </button>
  );
}
