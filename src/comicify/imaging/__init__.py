"""Image and video model calls: provider layer, request cache, provenance, usage.

    from comicify.imaging import Imaging
    result = Imaging(project).generate("flux-klein-edit", {"prompt": "..."}, [clay],
                                       out=path, stage="panel-render")

Models are referenced by name from `models.yaml`; `ImageModel` is the provider
contract (`FalImageModel` is the one implementation).
"""

from .base import ImageModel, InputImage, Media, ProviderResult
from .catalog import Catalog, MediaKind, ModelSpec, load_catalog, model_spec
from .fal import FalImageModel, ImagingConfigError, InputMode
from .service import ImageResult, Imaging, Provenance, cache_key, sidecar_path

__all__ = [
    "Catalog", "FalImageModel", "ImageModel", "ImageResult", "Imaging", "ImagingConfigError",
    "InputImage", "InputMode", "Media", "MediaKind", "ModelSpec", "Provenance",
    "ProviderResult", "cache_key", "load_catalog", "model_spec", "sidecar_path",
]
