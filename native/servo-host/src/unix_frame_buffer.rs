//! Qt 创建独占临时文件，渲染器仅映射已分配的容量。
use std::fs::OpenOptions;
use std::os::unix::fs::OpenOptionsExt;
use std::path::Path;

pub struct FrameBuffer {
    pixels: memmap2::MmapMut,
    generation: u64,
}

impl FrameBuffer {
    pub fn open(name: &str, capacity: usize, generation: u64) -> Option<Self> {
        let path = Path::new(name);
        if !path.file_name()?.to_str()?.starts_with("DriFox-Servo-")
            || !(1..=128 * 1024 * 1024).contains(&capacity)
        {
            return None;
        }
        let file = OpenOptions::new()
            .read(true)
            .write(true)
            .custom_flags(libc::O_NOFOLLOW)
            .open(path)
            .ok()?;
        let metadata = file.metadata().ok()?;
        if !metadata.is_file() || metadata.len() != capacity as u64 {
            return None;
        }
        // Qt 在尺寸变化时创建新文件，旧文件只解除链接，已存在的映射不会缩短。
        let pixels = unsafe { memmap2::MmapMut::map_mut(&file) }.ok()?;
        Some(Self { pixels, generation })
    }

    pub fn target(&mut self, len: usize) -> Option<(u64, &mut [u8])> {
        Some((self.generation, self.pixels.get_mut(..len)?))
    }
}
