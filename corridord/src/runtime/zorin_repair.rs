use super::{Reply, Request, error};
use serde_json::json;
use std::{
    path::PathBuf,
    sync::Arc,
    thread::{self, JoinHandle},
};

pub(super) struct ZorinRepair {
    marker: PathBuf,
    replay: Arc<dyn Fn() -> Result<(), String> + Send + Sync>,
    worker: Option<JoinHandle<Result<(), String>>>,
    result: Option<Result<(), String>>,
}

impl ZorinRepair {
    pub(super) fn new(marker: PathBuf, replay: impl Fn() -> Result<(), String> + Send + Sync + 'static) -> Self {
        Self {
            marker,
            replay: Arc::new(replay),
            worker: None,
            result: None,
        }
    }

    pub(super) fn active(&self) -> bool {
        self.worker.is_some()
    }

    pub(super) fn needed(&self) -> bool {
        self.marker.is_file()
    }

    pub(super) fn poll(&mut self) {
        if self.worker.as_ref().is_some_and(|worker| worker.is_finished()) {
            self.result =
                Some(self.worker.take().unwrap().join().unwrap_or_else(|_| {
                    Err("Journal recovery was interrupted. Check the disk before retrying.".into())
                }));
        }
    }

    pub(super) fn status(&self, stopped: bool) -> Reply {
        if self.active() {
            return json!({"ok":true, "state":"repairing"});
        }
        let needed = self.needed();
        let state = match (&self.result, needed) {
            (Some(Ok(())), false) => "complete",
            (Some(Err(_)), _) => "failed",
            (_, true) => "needed",
            _ => "idle",
        };
        json!({"ok":true, "state":state, "can_repair":needed && stopped,
               "message":self.result.as_ref().and_then(|result| result.as_ref().err())})
    }

    pub(super) fn request(&mut self, request: &Request, stopped: bool) -> Reply {
        self.poll();
        if request.as_object().is_none_or(|fields| fields.len() != 2) {
            return error("Choose a supported Zorin disk action.");
        }
        match request["action"].as_str() {
            Some("status") => return self.status(stopped),
            Some("confirm-replay") => {}
            _ => return error("Confirm journal replay to repair the Zorin disk."),
        }
        if self.active() {
            return self.status(stopped);
        }
        if !stopped {
            return error("Journal recovery requires a stopped Zorin door.");
        }
        // The helper verifies the filesystem offline. The marker advertises
        // recovery in Settings and can disappear before confirmation arrives.
        let replay = self.replay.clone();
        match thread::Builder::new()
            .name("zorin-repair".into())
            .spawn(move || replay())
        {
            Ok(worker) => {
                self.result = None;
                self.worker = Some(worker);
            }
            Err(_) => return error("Journal recovery could not start. Try again."),
        }
        self.status(stopped)
    }
}

impl Drop for ZorinRepair {
    fn drop(&mut self) {
        if let Some(worker) = self.worker.take() {
            let _ = worker.join();
        }
    }
}
