//! Windows 离屏画面使用渲染器创建的分页文件映射，控制消息仍走原管道。
use std::ptr::NonNull;
use winapi::um::handleapi::{CloseHandle, INVALID_HANDLE_VALUE};
use winapi::um::memoryapi::{CreateFileMappingW, FILE_MAP_WRITE, MapViewOfFile, UnmapViewOfFile};
use winapi::um::winnt::{HANDLE, PAGE_READWRITE};

pub struct FrameBuffer {
    address: NonNull<u8>,
    handle: HANDLE,
    capacity: usize,
    generation: u64,
}

impl FrameBuffer {
    pub fn open(name: &str, capacity: usize, generation: u64) -> Option<Self> {
        if !name.starts_with("DriFox-Servo-") || capacity == 0 || capacity > 128 * 1024 * 1024 {
            return None;
        }
        let name: Vec<u16> = name.encode_utf16().chain([0]).collect();
        // 低完整性的渲染器创建分页映射。Qt 只读打开，避免授予渲染器写宿主对象的权限。
        let (address, handle) = unsafe {
            let handle = CreateFileMappingW(
                INVALID_HANDLE_VALUE,
                std::ptr::null_mut(),
                PAGE_READWRITE,
                0,
                capacity as u32,
                name.as_ptr(),
            );
            if handle.is_null() {
                return None;
            }
            let address = MapViewOfFile(handle, FILE_MAP_WRITE, 0, 0, capacity);
            let Some(address) = NonNull::new(address.cast::<u8>()) else {
                CloseHandle(handle);
                return None;
            };
            (address, handle)
        };
        Some(Self {
            address,
            handle,
            capacity,
            generation,
        })
    }

    pub fn publish(&mut self, view_id: u32, width: u32, height: u32, pixels: &[u8]) -> bool {
        if pixels.len() > self.capacity {
            return false;
        }
        // 宿主循环收到上一帧 presented 之后才写，此映射与 read_to_image 的源缓冲区独立。
        let target = unsafe { std::slice::from_raw_parts_mut(self.address.as_ptr(), pixels.len()) };
        super::publish_rows(view_id, width, height, self.generation, target, pixels);
        true
    }

    pub fn publish_from_gl(
        &mut self,
        view_id: u32,
        width: u32,
        height: u32,
        pixels: &[u8],
    ) -> bool {
        if pixels.len() > self.capacity {
            return false;
        }
        let target = unsafe { std::slice::from_raw_parts_mut(self.address.as_ptr(), pixels.len()) };
        super::publish_rows_from_gl(view_id, width, height, self.generation, target, pixels);
        true
    }
}

impl Drop for FrameBuffer {
    fn drop(&mut self) {
        unsafe {
            UnmapViewOfFile(self.address.as_ptr().cast());
            CloseHandle(self.handle);
        }
    }
}
