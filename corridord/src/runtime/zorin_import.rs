use super::{Reply, Request, error};
use serde_json::json;
use std::{
    sync::Arc,
    thread::{self, JoinHandle},
};

type ImportJob = dyn Fn(Option<u32>) -> Reply + Send + Sync;

pub(super) struct ZorinImport {
    job: Arc<ImportJob>,
    worker: Option<JoinHandle<Reply>>,
    result: Reply,
}

impl ZorinImport {
    pub(super) fn new(job: impl Fn(Option<u32>) -> Reply + Send + Sync + 'static) -> Self {
        Self {
            job: Arc::new(job),
            worker: None,
            result: json!({"ok":true, "state":"idle"}),
        }
    }

    pub(super) fn active(&self) -> bool {
        self.worker.is_some()
    }

    pub(super) fn poll(&mut self) {
        if self.worker.as_ref().is_some_and(|worker| worker.is_finished()) {
            self.result = self
                .worker
                .take()
                .unwrap()
                .join()
                .unwrap_or_else(|_| error("The Zorin import was interrupted. Try again."));
        }
    }

    pub(super) fn request(&mut self, request: &Request, zorin_stopped: bool) -> Reply {
        self.poll();
        let fields = request.as_object().map_or(0, |fields| fields.len());
        match request["action"].as_str() {
            Some("status") if fields == 2 => return self.result.clone(),
            Some("start") if fields == 2 + usize::from(request.get("uid").is_some()) => {}
            _ => return error("Choose a supported Zorin import action."),
        }
        let uid = match request.get("uid") {
            None => None,
            Some(value) => match value.as_u64().and_then(|uid| u32::try_from(uid).ok()) {
                Some(uid @ 1000..=65533) => Some(uid),
                _ => return error("Choose a Zorin account from the list."),
            },
        };
        if self.active() {
            return self.result.clone();
        }
        if !zorin_stopped {
            return error("Shut down the Zorin door completely, then try importing again.");
        }
        let job = self.job.clone();
        match thread::Builder::new()
            .name("zorin-import".into())
            .spawn(move || job(uid))
        {
            Ok(worker) => {
                self.worker = Some(worker);
                self.result = json!({"ok":true, "state":"reading"});
            }
            Err(_) => self.result = error("The Zorin import could not start. Try again."),
        }
        self.result.clone()
    }
}
