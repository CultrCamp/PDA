import { useEffect, useMemo, useRef, useState } from "react";
import type { KeyboardEvent } from "react";
import { useI18n } from "./i18n/store.ts";
import { filterTimezones, listTimezones } from "./timezoneOptions";
import { Button } from "./ui/primitives";

type Props = {
  id: string;
  value: string;
  onChange: (value: string) => void;
  required?: boolean;
  disabled?: boolean;
  invalid?: boolean;
  describedBy?: string;
};

export function TimezoneSelect({
  id,
  value,
  onChange,
  required = true,
  disabled = false,
  invalid = false,
  describedBy,
}: Props) {
  const { t } = useI18n();
  const listId = `${id}-listbox`;
  const [inputValue, setInputValue] = useState(value);
  const [open, setOpen] = useState(false);
  const [searching, setSearching] = useState(false);
  const [highlighted, setHighlighted] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    setInputValue(value);
  }, [value]);

  const all = useMemo(() => listTimezones(), []);
  const options = useMemo(
    () => (searching ? filterTimezones(all, inputValue) : all),
    [all, inputValue, searching],
  );
  const activeIndex =
    options.length === 0 ? -1 : Math.min(highlighted, options.length - 1);
  const optionId = (index: number) => `${id}-option-${index}`;

  function openList() {
    setOpen(true);
    setSearching(false);
    const index = all.indexOf(value);
    setHighlighted(index >= 0 ? index : 0);
  }

  function select(zone: string) {
    setInputValue(zone);
    setSearching(false);
    setOpen(false);
    onChange(zone);
  }

  function handleInput(next: string) {
    setInputValue(next);
    setSearching(true);
    setOpen(true);
    setHighlighted(0);
    onChange(next);
  }

  function handleKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      if (!open) {
        openList();
        return;
      }
      if (options.length > 0) {
        setHighlighted((current) => Math.min(current + 1, options.length - 1));
      }
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      if (!open) {
        openList();
        return;
      }
      if (options.length > 0) {
        setHighlighted((current) => Math.max(current - 1, 0));
      }
    } else if (event.key === "Enter") {
      if (open && activeIndex >= 0) {
        event.preventDefault();
        select(options[activeIndex]);
      }
    } else if (event.key === "Escape") {
      if (open) {
        event.preventDefault();
        setOpen(false);
      }
    } else if (event.key === "Tab") {
      setOpen(false);
    }
  }

  return (
    <div className="timezone-combobox">
      <input
        ref={inputRef}
        id={id}
        role="combobox"
        aria-expanded={open}
        aria-controls={listId}
        aria-autocomplete="list"
        aria-activedescendant={
          open && activeIndex >= 0 ? optionId(activeIndex) : undefined
        }
        autoComplete="off"
        spellCheck={false}
        value={inputValue}
        onChange={(event) => handleInput(event.target.value)}
        onFocus={openList}
        onClick={() => {
          if (!open) openList();
        }}
        onBlur={() => setOpen(false)}
        onKeyDown={handleKeyDown}
        required={required}
        disabled={disabled}
        aria-invalid={invalid || undefined}
        aria-describedby={describedBy}
      />
      <Button
        type="button"
        size="sm"
        variant="ghost"
        className="timezone-toggle"
        aria-label={t("timezone.openList")}
        aria-haspopup="listbox"
        aria-expanded={open}
        tabIndex={-1}
        disabled={disabled}
        onMouseDown={(event) => event.preventDefault()}
        onClick={() => {
          if (open) {
            setOpen(false);
          } else {
            openList();
            inputRef.current?.focus();
          }
        }}
      >
        <span aria-hidden="true">▾</span>
      </Button>
      {open && (
        <ul
          id={listId}
          role="listbox"
          className="timezone-options"
          aria-label={t("timezone.list")}
        >
          {options.length === 0 && (
            <li role="presentation" className="timezone-empty">
              {t("timezone.empty")}
            </li>
          )}
          {options.map((zone, index) => (
            <li
              key={zone}
              id={optionId(index)}
              role="option"
              aria-selected={zone === value}
              className={`timezone-option${index === activeIndex ? " is-active" : ""}`}
              onMouseDown={(event) => {
                event.preventDefault();
                select(zone);
              }}
              onMouseEnter={() => setHighlighted(index)}
            >
              {zone}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
