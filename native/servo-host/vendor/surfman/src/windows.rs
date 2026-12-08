//! Windows uses WGL where GL/DX interop is available and ANGLE/WARP otherwise.

/// Runtime-selected Windows graphics backend.
pub mod backend {
    type Wgl = crate::wgl::device::Device;
    type Angle = crate::angle::device::Device;
    /// Backend-independent connection types.
    pub mod connection {
        /// Connection for the selected Windows backend.
        pub type Connection = crate::multi::connection::Connection<super::Wgl, super::Angle>;
    }
    /// Backend-independent context types.
    pub mod context {
        /// Context for the selected Windows backend.
        pub type Context = crate::multi::context::Context<super::Wgl, super::Angle>;
        /// ContextDescriptor for the selected Windows backend.
        pub type ContextDescriptor = crate::multi::context::ContextDescriptor<super::Wgl, super::Angle>;
    }
    /// Backend-independent device types.
    pub mod device {
        /// Device for the selected Windows backend.
        pub type Device = crate::multi::device::Device<super::Wgl, super::Angle>;
        /// Adapter for the selected Windows backend.
        pub type Adapter = crate::multi::device::Adapter<super::Wgl, super::Angle>;
    }
    /// Backend-independent surface types.
    pub mod surface {
        /// NativeWidget for the selected Windows backend.
        pub type NativeWidget = crate::multi::surface::NativeWidget<super::Wgl, super::Angle>;
        /// Surface for the selected Windows backend.
        pub type Surface = crate::multi::surface::Surface<super::Wgl, super::Angle>;
        /// SurfaceTexture for the selected Windows backend.
        pub type SurfaceTexture = crate::multi::surface::SurfaceTexture<super::Wgl, super::Angle>;
    }
}
