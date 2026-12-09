//! The Exa key behind web research.
//!
//! The key itself belongs to the system credential store. The running serve keeps
//! only an in-memory copy, handed over its bearer-guarded loopback route, so the
//! key never lands in SQLite, a config file, a transcript, or the engine's process
//! environment where model code could inherit it.

use serde::Serialize;
use tauri::Manager;

use crate::supervisor::ServeInfo;

const KEYCHAIN_SERVICE: &str = "dev.nurb.desktop.exa";
const KEYCHAIN_ACCOUNT: &str = "api-key";
const TIMEOUT: std::time::Duration = std::time::Duration::from_secs(30);

#[derive(Serialize, Clone, Debug, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct Setup {
    /// A key is saved on this computer. The key itself is never returned.
    pub has_key: bool,
    /// What the running engine reports. It may be configured by EXA_API_KEY even
    /// when nothing is saved here.
    pub configured: bool,
    pub source: Option<String>,
}

fn client() -> reqwest::blocking::Client {
    reqwest::blocking::Client::builder()
        .timeout(TIMEOUT)
        .build()
        .expect("a default HTTP client builds")
}

fn clean_key(key: &str) -> Result<String, String> {
    let key = key.trim();
    if key.is_empty() {
        return Err("Paste the Exa API key first.".into());
    }
    if key.contains(['\r', '\n']) {
        return Err("The key contains a line break. Paste it again on one line.".into());
    }
    Ok(key.to_string())
}

fn endpoint(serve: &ServeInfo) -> String {
    format!("{}/api/web-search", serve.url.trim_end_matches('/'))
}

fn answer(response: reqwest::blocking::Response) -> Result<serde_json::Value, String> {
    let status = response.status();
    let body = response.text().unwrap_or_default();
    if status.is_success() {
        return serde_json::from_str(&body)
            .map_err(|error| format!("the serve sent a broken answer: {error}"));
    }
    let detail = serde_json::from_str::<serde_json::Value>(&body)
        .ok()
        .and_then(|json| json.get("error")?.as_str().map(str::to_string))
        .unwrap_or_else(|| format!("the serve answered HTTP {status}"));
    Err(detail)
}

fn post_key(serve: &ServeInfo, key: &str, validate: bool) -> Result<serde_json::Value, String> {
    let response = client()
        .post(endpoint(serve))
        .bearer_auth(&serve.token)
        .json(&serde_json::json!({ "key": key, "validate": validate }))
        .send()
        .map_err(|error| format!("could not reach the engine: {error}"))?;
    answer(response)
}

fn read_engine(serve: &ServeInfo) -> Result<serde_json::Value, String> {
    let response = client()
        .get(endpoint(serve))
        .bearer_auth(&serve.token)
        .send()
        .map_err(|error| format!("could not reach the engine: {error}"))?;
    answer(response)
}

fn remove_engine(serve: &ServeInfo) -> Result<serde_json::Value, String> {
    let response = client()
        .delete(endpoint(serve))
        .bearer_auth(&serve.token)
        .send()
        .map_err(|error| format!("could not reach the engine: {error}"))?;
    answer(response)
}

fn setup(saved: Option<String>, engine: Option<serde_json::Value>) -> Setup {
    Setup {
        has_key: saved.is_some(),
        configured: engine
            .as_ref()
            .and_then(|json| json["configured"].as_bool())
            .unwrap_or(false),
        source: engine
            .as_ref()
            .and_then(|json| json["source"].as_str().map(str::to_string)),
    }
}

/// Hand the saved key to a serve that has just come up. Validation would cost the
/// person a search on every engine start, so startup only configures it; the first
/// real search reports a bad key honestly.
pub(crate) fn push_saved_key(serve: &ServeInfo) {
    let key = match crate::agents::read_secret(KEYCHAIN_SERVICE, KEYCHAIN_ACCOUNT) {
        Ok(Some(key)) => key,
        _ => return,
    };
    if let Err(error) = post_key(serve, &key, false) {
        eprintln!("[web-search] could not configure the engine: {error}");
    }
}

/// The setup card's state. It does not start the engine just to ask.
#[tauri::command]
pub async fn web_search_setup(app: tauri::AppHandle) -> Result<Setup, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let saved = crate::agents::read_secret(KEYCHAIN_SERVICE, KEYCHAIN_ACCOUNT)?;
        let engine = app
            .state::<crate::supervisor::Supervisor>()
            .published_live()
            .and_then(|serve| read_engine(&serve).ok());
        Ok(setup(saved, engine))
    })
    .await
    .map_err(|error| error.to_string())?
}

/// Validate one pasted key through the engine, save it in the system credential
/// store, and leave the running engine configured. Validation is real because a
/// key that only looks plausible would otherwise fail minutes into modelling.
#[tauri::command]
pub async fn web_search_save(app: tauri::AppHandle, key: String) -> Result<Setup, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let key = clean_key(&key)?;
        let previous = crate::agents::read_secret(KEYCHAIN_SERVICE, KEYCHAIN_ACCOUNT)
            .ok()
            .flatten();
        let serve = app.state::<crate::supervisor::Supervisor>().ensure()?;
        let engine = post_key(&serve, &key, true)?;
        if let Err(error) = crate::agents::save_secret(KEYCHAIN_SERVICE, KEYCHAIN_ACCOUNT, &key) {
            match previous {
                Some(previous) => {
                    let _ = post_key(&serve, &previous, false);
                }
                None => {
                    let _ = remove_engine(&serve);
                }
            }
            return Err(format!("Could not save the key: {error}"));
        }
        Ok(setup(Some(key), Some(engine)))
    })
    .await
    .map_err(|error| error.to_string())?
}

/// Remove the saved key and forget it in the running engine. An EXA_API_KEY the
/// person set themselves still applies and the engine says so as `environment`.
#[tauri::command]
pub async fn web_search_remove(app: tauri::AppHandle) -> Result<Setup, String> {
    tauri::async_runtime::spawn_blocking(move || {
        crate::agents::remove_secret(KEYCHAIN_SERVICE, KEYCHAIN_ACCOUNT)?;
        let engine = app
            .state::<crate::supervisor::Supervisor>()
            .published_live()
            .and_then(|serve| remove_engine(&serve).ok());
        Ok(setup(None, engine))
    })
    .await
    .map_err(|error| error.to_string())?
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_key_must_be_one_nonempty_line() {
        assert_eq!(clean_key("  key  ").unwrap(), "key");
        assert!(clean_key("   ").is_err());
        assert!(clean_key("one\ntwo").is_err());
    }

    #[test]
    fn setup_never_carries_the_key() {
        let state = setup(
            Some("secret".into()),
            Some(serde_json::json!({"configured": true, "source": "settings"})),
        );
        assert!(state.has_key);
        assert!(state.configured);
        assert_eq!(state.source.as_deref(), Some("settings"));
        let json = serde_json::to_string(&state).unwrap();
        assert!(json.contains("hasKey"));
        assert!(!json.contains("secret"));
    }
}
