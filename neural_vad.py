import os
import numpy as np
import threading

try:
    import onnxruntime as ort
    ORT_AVAILABLE = True
except ImportError:
    ORT_AVAILABLE = False

class NeuralVAD:
    def __init__(self, sample_rate=16000, threshold=0.2, ratio=0.3):
        self.sample_rate = sample_rate
        self.threshold = threshold
        self.ratio = ratio
        self._lock = threading.Lock()
        self.buffer = np.array([], dtype=np.float32)
        
        # Silero VAD state: [2, 1, 128] for this model
        self._state = np.zeros((2, 1, 128), dtype=np.float32)
        self._sr = np.array(sample_rate, dtype=np.int64)  # scalar

        # This ONNX model is Silero v5, whose input is the window *plus* the
        # previous 64 samples at 16 kHz (32 at 8 kHz). Feeding bare 512-sample
        # windows still runs, but the probability never passes ~0.27, so every
        # window reads as silence and the wake loop never fires. Measured on a
        # 5.5 s speech clip: without context max=0.266, 0/173 windows above the
        # 0.3 threshold; with context max=1.0, 106/173 above it.
        self._ctx_len = 64 if int(sample_rate) == 16000 else 32
        self._context = np.zeros(self._ctx_len, dtype=np.float32)
        
        self.model = None
        if not ORT_AVAILABLE:
            print("[NeuralVAD] onnxruntime not installed. VAD will be disabled.")
            return

        # Look for the model in the workspace first, then the user's cache.
        _here = os.path.dirname(os.path.abspath(__file__))
        model_paths = [
            os.path.join(_here, 'silero_vad.onnx'),
            os.path.expanduser('~/.cache/silero_vad.onnx'),
        ]
        
        for path in model_paths:
            if os.path.exists(path):
                try:
                    # Use CPU provider for maximum stability and to avoid CUDA segfaults
                    self.model = ort.InferenceSession(path, providers=['CPUExecutionProvider'])
                    print(f"[NeuralVAD] Model loaded successfully from {path}")
                    break
                except Exception as e:
                    print(f"[NeuralVAD] Failed to load model from {path}: {e}")

        if self.model is None:
            print("[NeuralVAD] No valid ONNX model found. VAD will be disabled.")

    def init_state(self):
        """Returns the initial state for the VAD model."""
        return np.zeros((2, 1, 128), dtype=np.float32)

    def get_prob(self, window, state, sr):
        """
        Returns (prob, new_state) for a given window, state, and sample rate.
        window: numpy array of shape (window_size,)
        state: numpy array of shape (2, 1, 128)
        sr: sample rate (int)
        """
        if self.model is None:
            return 0.0, state

        try:
            # Ensure window is float32 and correct shape
            window_input = np.asarray(window, dtype=np.float32).reshape(1, -1)
            state_input = np.asarray(state, dtype=np.float32)
            sr_input = np.array(sr, dtype=np.int64)
            
            ort_inputs = {
                self.model.get_inputs()[0].name: window_input,
                self.model.get_inputs()[1].name: state_input,
                self.model.get_inputs()[2].name: sr_input
            }
            outputs = self.model.run(None, ort_inputs)
            prob = outputs[0][0][0]  # shape [1, 1]
            new_state = outputs[1]
            return float(prob), new_state
        except Exception as e:
            print(f"[NeuralVAD] Inference error: {e}")
            return 0.0, state

    def is_speech(self, audio_chunk):
        """
        Returns True if speech is detected in the audio chunk.
        audio_chunk: numpy array of float32 samples
        """
        if self.model is None:
            return False

        try:
            # Ensure input is float32
            audio_chunk = np.asarray(audio_chunk, dtype=np.float32)
            
            # Append new audio to the internal buffer
            self.buffer = np.append(self.buffer, audio_chunk)
            
            # Silero VAD expects windows of 512 samples for 16kHz
            window_size = 512 if self.sample_rate == 16000 else 256
            
            if len(self.buffer) < window_size:
                return False

            # Process as many full windows as possible
            num_windows = len(self.buffer) // window_size
            windows = self.buffer[:num_windows * window_size].reshape(num_windows, window_size)
            
            # Keep the remainder in the buffer for the next call
            self.buffer = self.buffer[num_windows * window_size:]

            speech_count = 0
            with self._lock:
                state = self._state.copy()
                sr = self._sr
                context = self._context
                for w in windows:
                    # Prepend the carried context, as Silero v5 requires.
                    window_input = np.concatenate(
                        [context, w]).reshape(1, -1).astype(np.float32)
                    ort_inputs = {
                        self.model.get_inputs()[0].name: window_input,
                        self.model.get_inputs()[1].name: state.astype(np.float32),
                        self.model.get_inputs()[2].name: sr
                    }
                    outputs = self.model.run(None, ort_inputs)
                    output = outputs[0]
                    state = outputs[1]
                    context = window_input[0, -self._ctx_len:]
                    if output >= self.threshold:
                        speech_count += 1
                self._state = state
                self._context = context
            
            return (speech_count / len(windows)) >= self.ratio if len(windows) > 0 else False

        except Exception as e:
            print(f"[NeuralVAD] Inference error: {e}")
            return False
