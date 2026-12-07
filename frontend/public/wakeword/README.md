# Wake word models ([custom] hands-free voice mode)

Pre-trained models from [openWakeWord](https://github.com/dscripka/openWakeWord)
release v0.5.1 by David Scripka, used unmodified:

| File | Role |
|---|---|
| `melspectrogram.onnx` | audio -> mel spectrogram |
| `embedding_model.onnx` | 76x32 mel window -> 96-dim embedding (Google speech_embedding port) |
| `hey_jarvis_v0.1.onnx` | 16x96 embeddings -> "hey jarvis" probability |

License: the openWakeWord code is Apache-2.0; the **pre-trained models are
CC BY-NC-SA 4.0** (non-commercial). Fine for this personal fork; replace them
before any commercial use.

`capture-worklet.js` is ours (AudioWorklet that forwards mic frames).
