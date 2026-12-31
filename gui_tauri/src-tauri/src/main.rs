// Prevents an additional console window on Windows in release builds.
// DO NOT REMOVE!!
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

fn main() {
    // The window itself (title, size, and the http://127.0.0.1:8000 URL)
    // is declared in tauri.conf.json; no custom commands are needed yet
    // because the shell only displays the existing local PWA.
    tauri::Builder::default()
        .run(tauri::generate_context!())
        .expect("error while running ArtForge (Tauri)");
}
