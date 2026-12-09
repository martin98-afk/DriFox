//! 网页位置请求只在 Servo 发出授权后的定位调用时转到 Qt。
use crate::message;
use serde_json::json;
use servo::{
    GeolocationDelegate, GeolocationError, GeolocationPositionData, GeolocationWatchId,
    PositionRequest, PositionWatch, WebView,
};
use std::cell::{Cell, RefCell};
use std::collections::BTreeMap;

enum Query {
    Once(PositionRequest),
    Watch(PositionWatch),
}

#[derive(Default)]
pub struct Location {
    pub view: u32,
    next: Cell<u64>,
    queries: RefCell<BTreeMap<u64, Query>>,
}

impl Location {
    fn start(&self, query: Query) {
        let key = self.next.get() + 1;
        self.next.set(key);
        let watch = matches!(&query, Query::Watch(_));
        self.queries.borrow_mut().insert(key, query);
        message(self.view, json!({"event":"locate","key":key,"watch":watch}));
    }
    pub fn answer(&self, key: u64, position: Option<GeolocationPositionData>) {
        let mut queries = self.queries.borrow_mut();
        if let Some(Query::Watch(watch)) = queries.get(&key) {
            if let Some(position) = position {
                watch.update(position);
            } else {
                watch.error(GeolocationError::position_unavailable("系统定位服务不可用"));
            }
        } else if let Some(Query::Once(request)) = queries.remove(&key) {
            if let Some(position) = position {
                request.success(position);
            } else {
                request.failure(GeolocationError::position_unavailable("系统定位服务不可用"));
            }
        }
    }
    pub fn clear(&self) {
        for (key, _) in std::mem::take(&mut *self.queries.borrow_mut()) {
            message(self.view, json!({"event":"stop_location","key":key}));
        }
    }
}

impl GeolocationDelegate for Location {
    fn request_position(&self, _: WebView, request: PositionRequest) {
        self.start(Query::Once(request));
    }
    fn start_watch(&self, _: WebView, watch: PositionWatch) {
        self.start(Query::Watch(watch));
    }
    fn stop_watch(&self, _: WebView, id: &GeolocationWatchId) {
        let key = self
            .queries
            .borrow()
            .iter()
            .find_map(|(key, query)| match query {
                Query::Watch(watch) if &watch.id() == id => Some(*key),
                _ => None,
            });
        if let Some(key) = key {
            self.queries.borrow_mut().remove(&key);
            message(self.view, json!({"event":"stop_location","key":key}));
        }
    }
}
