import { useState } from "react";
import { Pencil } from "lucide-react";
import { errorMessage, put } from "../api";
import {
  nutrientKeys,
  nutrientLabels,
  type Nutrients,
  type Settings,
} from "../types";
import { Busy, Modal, Notice } from "./ui";

export function GoalFields({
  goals,
  disabled,
  onChange,
}: {
  goals: Nutrients;
  disabled: boolean;
  onChange: (goals: Nutrients) => void;
}) {
  return (
    <>
      <p className="section-copy">
        Goals apply to every day. Leave a field blank to remove its goal.
      </p>
      <div className="nutrient-inputs">
        {nutrientKeys.map((key) => (
          <label key={key}>
            {nutrientLabels[key]}
            <div className="unit-input">
              <input
                aria-label={`${nutrientLabels[key]} daily target`}
                inputMode="decimal"
                disabled={disabled}
                value={goals[key] ?? ""}
                placeholder="Not set"
                onChange={(event) =>
                  onChange({ ...goals, [key]: event.target.value || null })
                }
              />
              <span>{key === "kcal" ? "kcal" : "g"}</span>
            </div>
          </label>
        ))}
      </div>
    </>
  );
}

export function DailyGoals({
  settings,
  onRefresh,
}: {
  settings: Settings;
  onRefresh: (quiet?: boolean) => Promise<void>;
}) {
  const [draft, setDraft] = useState<Settings | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  function close() {
    if (!saving) setDraft(null);
  }

  async function save() {
    if (!draft || saving) return;
    setSaving(true);
    setError("");
    try {
      await put<Settings>("/settings", draft);
      await onRefresh(true);
      setDraft(null);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setSaving(false);
    }
  }

  return (
    <>
      <button
        className="text-button"
        disabled={!settings.revision}
        onClick={() => {
          setError("");
          setDraft(settings);
        }}
      >
        <Pencil size={14} /> Edit daily goals
      </button>
      {draft && (
        <Modal title="Edit daily goals" onClose={close}>
          <form
            className="form-stack"
            onSubmit={(event) => {
              event.preventDefault();
              void save();
            }}
          >
            <GoalFields
              goals={draft.goals}
              disabled={saving}
              onChange={(goals) => setDraft({ ...draft, goals })}
            />
            {error && <Notice>{error}</Notice>}
            <div className="modal-actions">
              <button
                type="button"
                className="button button-secondary"
                disabled={saving}
                onClick={close}
              >
                Cancel
              </button>
              <button className="button button-primary" disabled={saving}>
                {saving ? <Busy /> : "Save goals"}
              </button>
            </div>
          </form>
        </Modal>
      )}
    </>
  );
}
