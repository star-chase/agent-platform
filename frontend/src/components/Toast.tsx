import { createContext, useCallback, useContext, useMemo, useRef, useState, type ReactNode } from "react";
import { AlertTriangle, CheckCircle2, Info, X, XCircle } from "lucide-react";

type ToastKind = "success" | "info" | "warning" | "error";

interface ToastItem {
  id: number;
  kind: ToastKind;
  message: string;
}

interface ToastContextValue {
  push: (message: string, kind?: ToastKind) => void;
}

const ToastContext = createContext<ToastContextValue>({ push: () => {} });

export function useToast() {
  return useContext(ToastContext);
}

const KIND_STYLES: Record<ToastKind, { border: string; icon: ReactNode }> = {
  success: {
    border: "var(--success-border)",
    icon: <CheckCircle2 className="h-4 w-4 shrink-0" style={{ color: "var(--success)" }} />,
  },
  info: {
    border: "var(--info-border)",
    icon: <Info className="h-4 w-4 shrink-0" style={{ color: "var(--info)" }} />,
  },
  warning: {
    border: "var(--warn-border)",
    icon: <AlertTriangle className="h-4 w-4 shrink-0" style={{ color: "var(--warn)" }} />,
  },
  error: {
    border: "var(--danger-border)",
    icon: <XCircle className="h-4 w-4 shrink-0" style={{ color: "var(--danger)" }} />,
  },
};

export function ToastProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<ToastItem[]>([]);
  const nextIdRef = useRef(1);

  const dismiss = useCallback((id: number) => {
    setItems((prev) => prev.filter((item) => item.id !== id));
  }, []);

  const push = useCallback(
    (message: string, kind: ToastKind = "info") => {
      const id = nextIdRef.current++;
      setItems((prev) => [...prev.slice(-3), { id, kind, message }]);
      window.setTimeout(() => {
        dismiss(id);
      }, 3400);
    },
    [dismiss]
  );

  const value = useMemo(() => ({ push }), [push]);

  return (
    <ToastContext.Provider value={value}>
      {children}
      <div
        aria-live="polite"
        className="pointer-events-none fixed bottom-4 right-4 z-[70] flex w-full max-w-sm flex-col gap-2 px-4 sm:px-0"
      >
        {items.map((item) => {
          const meta = KIND_STYLES[item.kind];
          return (
            <div
              key={item.id}
              className="surface-glass animate-toast-in pointer-events-auto flex items-center gap-2.5 rounded-xl px-3.5 py-2.5 text-xs shadow-lg"
              style={{
                borderColor: meta.border,
                color: "var(--text-primary)",
                boxShadow: "var(--shadow-lg)",
              }}
            >
              {meta.icon}
              <span className="min-w-0 flex-1 leading-snug">{item.message}</span>
              <button
                type="button"
                onClick={() => dismiss(item.id)}
                className="btn-ghost rounded-md p-1"
                aria-label="关闭通知"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            </div>
          );
        })}
      </div>
    </ToastContext.Provider>
  );
}
