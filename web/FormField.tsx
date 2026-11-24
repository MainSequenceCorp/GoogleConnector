import { useEffect, useId, useRef, useState, type ComponentProps } from "react";
import { Button, Field } from "@dev-mainsequence/command-center-sdk/controls";
import "./form-field.css";

type FormFieldProps = ComponentProps<typeof Field> & { help?: string };

export function FormField({ label, description, help, requiredIndicator = "*", ...props }: FormFieldProps) {
  const helpId = useId();
  const [mode, setMode] = useState<"preview" | "pinned" | null>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const tooltip = useRef<HTMLSpanElement>(null);
  const dismissTimer = useRef<number>(undefined);
  const expanded = mode !== null;

  useEffect(() => () => window.clearTimeout(dismissTimer.current), []);
  useEffect(() => {
    if (!expanded) return;
    const dismissOutside = (event: MouseEvent) => {
      if (event.target instanceof Node && !trigger.current?.contains(event.target) && !tooltip.current?.contains(event.target)) setMode(null);
    };
    const dismissOnEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !event.defaultPrevented) setMode(null);
    };
    // On touch, let the pressed control receive the tap before the help row collapses.
    document.addEventListener("click", dismissOutside);
    document.addEventListener("keydown", dismissOnEscape);
    return () => {
      document.removeEventListener("click", dismissOutside);
      document.removeEventListener("keydown", dismissOnEscape);
    };
  }, [expanded]);

  function preview() {
    window.clearTimeout(dismissTimer.current);
    setMode(current => current ?? "preview");
  }

  function leavePreview() {
    window.clearTimeout(dismissTimer.current);
    // Give the pointer time to cross from the icon to the help text.
    dismissTimer.current = window.setTimeout(() => {
      if (trigger.current?.matches(":hover, :focus-visible") || tooltip.current?.matches(":hover")) return;
      setMode(current => current === "preview" ? null : current);
    }, 180);
  }

  if (!help) return <Field {...props} label={label} description={description} requiredIndicator={requiredIndicator} />;

  return (
    <div className="erp-form-field">
      <Field {...props} label={label} requiredIndicator={requiredIndicator} description={description} />
      <Button
        ref={trigger}
        type="button"
        variant="ghost"
        iconOnly
        className="erp-form-field__help-button"
        aria-label={typeof label === "string" ? `Help for ${label}` : "Field help"}
        aria-expanded={expanded}
        aria-controls={helpId}
        aria-describedby={helpId}
        onPointerEnter={event => { if (event.pointerType !== "touch") preview(); }}
        onPointerLeave={leavePreview}
        onFocus={event => { if (event.currentTarget.matches(":focus-visible")) preview(); }}
        onBlur={leavePreview}
        onClick={() => setMode(current => current === "pinned" ? null : "pinned")}
      >
        <svg aria-hidden="true" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.5">
          <circle cx="10" cy="10" r="8" />
          <path d="M10 9.5v4.25" strokeLinecap="round" />
          <circle cx="10" cy="6.5" r="1" fill="currentColor" stroke="none" />
        </svg>
      </Button>
      <span
        className="erp-form-field__help"
        id={helpId}
        ref={tooltip}
        role="tooltip"
        hidden={!expanded}
        onPointerEnter={() => window.clearTimeout(dismissTimer.current)}
        onPointerLeave={leavePreview}
      >
        {help}
      </span>
    </div>
  );
}
