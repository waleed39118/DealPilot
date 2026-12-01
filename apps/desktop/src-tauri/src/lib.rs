//! Native shell: hosts the web UI with a strict CSP and signed auto-updates.
//! All business logic lives in the backend; the shell holds no secrets.

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_updater::Builder::new().build())
        .run(tauri::generate_context!())
        .expect("error while running DealPilot");
}
