import { invoke } from "@tauri-apps/api/core";
import { openUrl } from "@tauri-apps/plugin-opener";
import { useEffect, useState, type FormEvent } from "react";
import { Button, Icon } from "@nurb/ui";
import { credentialStore } from "./platform";

type Setup = {
  hasKey: boolean;
  configured: boolean;
  source: string | null;
};

const inputClass =
  "h-8 w-full rounded-[3px] border border-line bg-ground px-3 font-mono text-[11px] text-ink placeholder:text-faint focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-accent";

function statusLine(setup: Setup | null) {
  if (!setup) return "Checking web search";
  if (!setup.configured) return setup.hasKey ? "Key saved, not active in the engine" : "Not set up";
  if (setup.source === "settings") return "Ready";
  if (setup.source === "environment") return "Using EXA_API_KEY from the environment";
  return "Ready";
}

/** The Exa key that lets an agent research published dimensions without asking for them. */
export default function WebSearchSetting() {
  const [setup, setSetup] = useState<Setup | null>(null);
  const [key, setKey] = useState("");
  const [busy, setBusy] = useState<"save" | "remove" | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    invoke<Setup>("web_search_setup")
      .then((value) => live && setSetup(value))
      .catch((e) => live && setError(e instanceof Error ? e.message : String(e)));
    return () => {
      live = false;
    };
  }, []);

  const save = async (event: FormEvent) => {
    event.preventDefault();
    setBusy("save");
    setError(null);
    try {
      setSetup(await invoke<Setup>("web_search_save", { key }));
      setKey("");
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  };

  const remove = async () => {
    setBusy("remove");
    setError(null);
    try {
      setSetup(await invoke<Setup>("web_search_remove"));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="flex flex-col gap-3 border-t border-line-soft pt-4">
      <div className="flex flex-col gap-1">
        <h3 className="font-display text-[15px] leading-5 tracking-tight text-ink">Web search</h3>
        <p className="text-[13px] leading-[18px] text-muted">
          Lets the agent look up published dimensions in datasheets, standards and manufacturers' pages. Search queries and
          requested URLs go to Exa and use your Exa account. Saving checks the key with one small search.
        </p>
      </div>
      <div className="flex items-center gap-2">
        {setup?.configured ? <Icon name="check" className="text-pass" /> : null}
        <span className={`mono-caption uppercase ${setup?.configured ? "text-pass" : "text-muted"}`} role="status">
          {statusLine(setup)}
        </span>
        {setup?.hasKey ? (
          <button
            type="button"
            disabled={busy !== null}
            onClick={() => void remove()}
            className="chrome mono-caption ml-auto uppercase text-faint transition-colors hover:text-fail disabled:opacity-50"
          >
            {busy === "remove" ? "Removing" : "Remove key"}
          </button>
        ) : null}
      </div>
      <form className="flex flex-col gap-2" onSubmit={(event) => void save(event)}>
        <input
          aria-label="Exa API key"
          placeholder={setup?.hasKey ? "Key saved. Paste a new one to replace it" : "Paste your Exa API key"}
          className={inputClass}
          type="password"
          value={key}
          onChange={(event) => setKey(event.target.value)}
          autoComplete="off"
        />
        <div className="flex items-center justify-between gap-4">
          <span className="mono-caption text-muted">Stored in {credentialStore()}</span>
          <button
            type="button"
            className="chrome mono-caption shrink-0 font-medium text-accent-ink transition-colors hover:text-accent"
            onClick={() => openUrl("https://dashboard.exa.ai/api-keys").catch(() => {})}
          >
            Create a key on Exa
          </button>
        </div>
        <Button className="self-start" disabled={!key.trim() || busy !== null} type="submit">
          {busy === "save" ? "Checking key" : setup?.hasKey ? "Replace key" : "Save key"}
        </Button>
      </form>
      {error ? (
        <p className="mono-label text-fail" role="alert">
          {error}
        </p>
      ) : null}
    </div>
  );
}
