import type { ComponentPropsWithRef, ReactNode } from "react";

// Atomic design components mirroring the Penpot `PDA` Components page
// (Button, Badge, StatusChip, CompanionAvatar). All colors consume the
// semantic `--color-*` tokens so the active color scheme applies.

export type ButtonVariant = "primary" | "secondary" | "ghost";
export type ButtonSize = "sm" | "md";

export interface ButtonProps extends ComponentPropsWithRef<"button"> {
  readonly variant?: ButtonVariant;
  readonly size?: ButtonSize;
  readonly icon?: ReactNode;
  /** Align to the start of a column flex container instead of stretching (Hug). */
  readonly hug?: boolean;
}

export function Button({
  variant = "secondary",
  size = "md",
  icon,
  className,
  children,
  type = "button",
  hug = false,
  ...rest
}: ButtonProps) {
  return (
    <button
      type={type}
      className={[
        "ui-button",
        `ui-button-${variant}`,
        `ui-button-${size}`,
        hug ? "ui-button-hug" : undefined,
        className,
      ]
        .filter(Boolean)
        .join(" ")}
      {...rest}
    >
      {icon}
      {children}
    </button>
  );
}

export type BadgeTone = "danger" | "warning" | "info" | "success" | "neutral";

export interface BadgeProps {
  readonly tone?: BadgeTone;
  readonly className?: string;
  readonly children: ReactNode;
}

export function Badge({ tone = "neutral", className, children }: BadgeProps) {
  return (
    <span className={["ui-badge", `ui-badge-${tone}`, className].filter(Boolean).join(" ")}>
      {children}
    </span>
  );
}

export type StatusChipState = "normal" | "warning" | "offline";

export interface StatusChipProps {
  readonly state?: StatusChipState;
  readonly className?: string;
  readonly children: ReactNode;
}

export function StatusChip({ state = "normal", className, children }: StatusChipProps) {
  return (
    <span
      className={["ui-status-chip", className].filter(Boolean).join(" ")}
      data-state={state}
    >
      <span className="ui-status-dot" aria-hidden="true" />
      <span className="ui-status-label">{children}</span>
    </span>
  );
}

export interface CompanionAvatarProps {
  readonly name?: string | null;
  readonly src?: string | null;
  readonly size?: number;
  readonly className?: string;
}

export function CompanionAvatar({ name, src, size = 32, className }: CompanionAvatarProps) {
  const initial = (name ?? "").trim().slice(0, 1) || "AI";
  return (
    <span
      className={["ui-avatar", className].filter(Boolean).join(" ")}
      style={{ width: size, height: size, fontSize: Math.max(11, Math.round(size * 0.42)) }}
      aria-hidden="true"
    >
      {src ? <img src={src} alt="" className="ui-avatar-image" /> : initial}
    </span>
  );
}
