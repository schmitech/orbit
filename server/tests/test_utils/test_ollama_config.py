import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from utils.ollama_utils import OllamaConfig


def test_ollama_inference_resolves_use_preset_without_default_model():
    config = {
        "inference": {
            "ollama": {
                "enabled": True,
                "use_preset": "smollm2-1.7b-cpu",
            }
        },
        "ollama_presets": {
            "smollm2-1.7b-cpu": {
                "base_url": "http://localhost:11434",
                "model": "SmolLM2:latest",
                "temperature": 0.6,
            }
        },
    }

    ollama_config = OllamaConfig(config, "inference")

    assert ollama_config.model == "SmolLM2:latest"
    assert ollama_config.temperature == 0.6


def test_ollama_inference_requires_model_or_valid_preset():
    config = {
        "inference": {
            "ollama": {
                "enabled": True,
            }
        }
    }

    with pytest.raises(ValueError, match="Ollama inference model is not configured"):
        OllamaConfig(config, "inference")


def test_ollama_inference_rejects_unknown_preset():
    config = {
        "inference": {
            "ollama": {
                "enabled": True,
                "use_preset": "missing-preset",
            }
        },
        "ollama_presets": {},
    }

    with pytest.raises(ValueError, match="missing-preset"):
        OllamaConfig(config, "inference")


def _shared_model_config(**vision):
    return {
        "inference": {"ollama": {"use_preset": "gemma4-e2b-cpu"}},
        "ollama_presets": {
            "gemma4-e2b-cpu": {"base_url": "http://localhost:11434", "model": "gemma4:e2b", "num_threads": 6}
        },
        "visions": {"ollama": {"base_url": "http://localhost:11434", "model": "gemma4:e2b", **vision}},
    }


def test_vision_reuses_inference_threads_for_shared_model():
    # Otherwise alternating chat and vision reloads the model on every switch
    assert OllamaConfig(_shared_model_config(), "vision").load_options == {"num_thread": 6}


def test_vision_reuses_inference_threads_when_preset_already_resolved():
    config = _shared_model_config()
    config["inference"]["ollama"] = config.pop("ollama_presets")["gemma4-e2b-cpu"]
    assert OllamaConfig(config, "vision").load_options == {"num_thread": 6}


@pytest.mark.parametrize(
    "vision,expected",
    [
        ({"num_threads": 2}, {"num_thread": 2}),  # explicit setting wins
        ({"model": "qwen3-vl:8b"}, {}),  # different model
        ({"base_url": "http://other:11434"}, {}),  # different server
    ],
)
def test_vision_does_not_reuse_inference_threads(vision, expected):
    assert OllamaConfig(_shared_model_config(**vision), "vision").load_options == expected


def test_vision_ignores_broken_inference_preset():
    config = _shared_model_config()
    config["ollama_presets"] = {}
    assert OllamaConfig(config, "vision").load_options == {}


@pytest.mark.parametrize("path", ["upload", "document_ocr"])
async def test_file_processing_paths_share_inference_threads(path):
    # These callers build a reduced config for the vision service
    from ai_services import AIServiceFactory, ServiceType
    from ai_services.registry import register_all_services
    from services.file_processing.ai_document_processor import AIDocumentProcessor
    from services.file_processing.file_processing_service import FileProcessingService

    config = _shared_model_config()
    config["visions"]["ollama"]["enabled"] = True
    config["ocr"] = {"ollama": {"enabled": True}}
    config["files"] = {"processing": {"ai_document": {"provider": "ollama"}}}
    AIServiceFactory.clear_cache()
    register_all_services(config)
    try:
        if path == "upload":
            service = FileProcessingService.__new__(FileProcessingService)
            service.app_state, service.config = None, config
            vision = await service._create_vision_service("ollama")
        else:
            ocr = AIDocumentProcessor(enabled=True, config=config)._get_ocr_service()
            with pytest.MonkeyPatch.context() as mp:
                from ai_services.implementations.vision.ollama_vision_service import OllamaVisionService

                async def initialized(_self):
                    return True

                mp.setattr(OllamaVisionService, "initialize", initialized)
                await ocr.initialize()
            vision = AIServiceFactory.get_cached_service(ServiceType.VISION, "ollama")
        assert vision.ollama_config.load_options == {"num_thread": 6}
    finally:
        AIServiceFactory.clear_cache()
