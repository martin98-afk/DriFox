//! 页面请求的桌面控件。每个视图独立保管尚未答复的请求。
use std::collections::BTreeMap;
use std::path::PathBuf;

use serde_json::{Value, json};
use servo::{EmbedderControl, EmbedderControlId, SimpleDialog};

use crate::message;

#[derive(Default)]
pub struct Controls {
    next: u64,
    pending: BTreeMap<u64, EmbedderControl>,
    permissions: BTreeMap<u64, servo::PermissionRequest>,
    authentications: BTreeMap<u64, servo::AuthenticationRequest>,
}

impl Controls {
    pub fn show(&mut self, view: u32, control: EmbedderControl) {
        let mut event = match &control {
            EmbedderControl::InputMethod(input) => {
                let rect = input.position();
                json!({"kind":"ime","rect":[rect.min.x, rect.min.y, rect.width(), rect.height()],
                    "type":input.input_method_type(),"multiline":input.multiline()})
            }
            EmbedderControl::FilePicker(picker) => {
                json!({"kind":"file","multiple":picker.allow_select_multiple(),
                "filters":picker.filter_patterns()})
            }
            EmbedderControl::ColorPicker(picker) => {
                json!({"kind":"color","color":picker.current_color()})
            }
            EmbedderControl::SelectElement(select) => {
                json!({"kind":"select","options":select.options(),
                "selected":select.selected_options(),"multiple":select.allow_select_multiple()})
            }
            EmbedderControl::SimpleDialog(SimpleDialog::Alert(d)) => {
                json!({"kind":"alert","text":d.message()})
            }
            EmbedderControl::SimpleDialog(SimpleDialog::Confirm(d)) => {
                json!({"kind":"confirm","text":d.message()})
            }
            EmbedderControl::SimpleDialog(SimpleDialog::Prompt(d)) => {
                json!({"kind":"prompt","text":d.message(),"value":d.current_value()})
            }
            // 聊天卡片和浏览器已经提供各自的右键菜单。
            EmbedderControl::ContextMenu(_) => return,
        };
        self.next += 1;
        event["event"] = json!("control");
        event["id"] = json!(self.next);
        self.pending.insert(self.next, control);
        message(view, event);
    }

    pub fn hide(&mut self, view: u32, id: EmbedderControlId) {
        if let Some(key) = self
            .pending
            .iter()
            .find(|(_, control)| control.id() == id)
            .map(|(key, _)| *key)
        {
            self.pending.remove(&key);
            message(view, json!({"event":"hide_control","id":key}));
        }
    }

    pub fn permission(&mut self, view: u32, request: servo::PermissionRequest) {
        self.next += 1;
        message(
            view,
            json!({"event":"control","kind":"permission","id":self.next,"feature":format!("{:?}",request.feature())}),
        );
        self.permissions.insert(self.next, request);
    }

    pub fn authenticate(&mut self, view: u32, request: servo::AuthenticationRequest) {
        self.next += 1;
        message(
            view,
            json!({"event":"control","kind":"auth","id":self.next,
            "origin":request.url().origin().ascii_serialization(),"proxy":request.for_proxy()}),
        );
        self.authentications.insert(self.next, request);
    }

    pub fn clear(&mut self, view: u32) {
        for (key, request) in std::mem::take(&mut self.permissions) {
            request.deny();
            message(view, json!({"event":"hide_control","id":key}));
        }
        for (key, _) in std::mem::take(&mut self.authentications) {
            message(view, json!({"event":"hide_control","id":key}));
        }
        for (key, _) in std::mem::take(&mut self.pending) {
            message(view, json!({"event":"hide_control","id":key}));
        }
    }

    pub fn answer(&mut self, key: u64, value: Value) {
        if let Some(request) = self.permissions.remove(&key) {
            if value == true {
                request.allow();
            } else {
                request.deny();
            }
            return;
        }
        if let Some(request) = self.authentications.remove(&key) {
            if let (Some(user), Some(password)) =
                (value["user"].as_str(), value["password"].as_str())
            {
                request.authenticate(user.to_owned(), password.to_owned());
            }
            return;
        }
        let Some(control) = self.pending.remove(&key) else {
            return;
        };
        if value.is_null() {
            return;
        }
        match control {
            EmbedderControl::SimpleDialog(SimpleDialog::Prompt(mut dialog)) => {
                if let Some(text) = value.as_str() {
                    dialog.set_current_value(text);
                    dialog.confirm();
                }
            }
            EmbedderControl::SimpleDialog(dialog) if value == true => dialog.confirm(),
            EmbedderControl::ColorPicker(mut picker) => {
                if let Ok(color) = serde_json::from_value(value) {
                    picker.select(Some(color));
                    picker.submit();
                }
            }
            EmbedderControl::SelectElement(mut select) => {
                if let Ok(options) = serde_json::from_value(value) {
                    select.select(options);
                    select.submit();
                }
            }
            EmbedderControl::FilePicker(mut picker) => {
                if let Ok(paths) = serde_json::from_value::<Vec<PathBuf>>(value) {
                    picker.select(&paths);
                    picker.submit();
                }
            }
            _ => {}
        }
    }
}
