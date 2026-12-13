"""How much of a local model goes onto the graphics card, and reading what is needed from the model file."""

import struct

from studio import llm


def gguf(path, pairs):
    def text(value):
        raw = value.encode("utf-8")
        return struct.pack("<Q", len(raw)) + raw
    body = b"GGUF" + struct.pack("<IQQ", 3, 0, len(pairs))
    for key, kind, value in pairs:
        body += text(key) + struct.pack("<I", kind)
        if kind == 8:
            body += text(value)
        elif kind == 9:
            body += struct.pack("<IQ", 4, len(value)) + b"".join(struct.pack("<I", item) for item in value)
        elif kind == 4:
            body += struct.pack("<I", value)
    path.write_bytes(body)
    return path


def test_layer_count_and_width_are_read_from_the_model_file(tmp_path):
    model = gguf(tmp_path / "m.gguf", [("general.architecture", 8, "llama"), ("tokenizer.some_list", 9, [1, 2, 3]),
                                       ("llama.block_count", 4, 40), ("llama.embedding_length", 4, 5120)])
    assert llm.gguf_shape(model) == (40, 5120)


def test_an_unreadable_model_file_gets_safe_defaults(tmp_path):
    broken = tmp_path / "broken.gguf"
    broken.write_bytes(b"not a model")
    assert llm.gguf_shape(broken) == (32, 4096)
    assert llm.gguf_shape(tmp_path / "missing.gguf") == (32, 4096)


SAKURA_13B = (9450 * 1048576, (40, 5120))           # the file size and shape of the model this was measured with


def test_everything_goes_on_the_card_only_when_it_really_fits():
    assert llm.layers_for(*SAKURA_13B, free_mb=16000, wanted=99) == 99
    assert llm.layers_for(*SAKURA_13B, free_mb=16000, wanted=20) == 20          # a limit set by the user is kept


def test_a_busy_card_gets_fewer_layers_and_keeps_room_for_the_desktop():
    size, shape = SAKURA_13B
    layers = llm.layers_for(size, shape, free_mb=12000, wanted=99)
    assert 20 < layers < 41
    on_card_mb = layers * size / 1048576 * 0.96 / 41 + 1600 + 2400              # weights + context cache + backend overhead
    assert 12000 - on_card_mb >= llm.VRAM_HEADROOM_MB


def test_fewer_layers_as_less_memory_is_free_down_to_none():
    counts = [llm.layers_for(*SAKURA_13B, free_mb=free, wanted=99) for free in (12000, 9000, 6000, 4000, 1000)]
    assert counts == sorted(counts, reverse=True) and counts[-1] == 0 and counts[-2] == 0


def test_no_graphics_card_means_processor_only(tmp_path, monkeypatch):
    model = gguf(tmp_path / "m.gguf", [("llama.block_count", 4, 40), ("llama.embedding_length", 4, 5120)])
    monkeypatch.setattr(llm.settings_module, "gpu_info", lambda: None)
    assert llm.LocalServer.layers_that_fit(model, 99) == 0
    monkeypatch.setattr(llm.settings_module, "gpu_info", lambda: {"free_mb": 16000, "total_mb": 16376, "name": "x"})
    assert llm.LocalServer.layers_that_fit(model, 99) == 99
