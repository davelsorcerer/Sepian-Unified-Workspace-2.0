class MoodController:
    def __init__(self, app):
        self.app = app

    def update_mood_context(self):
        """
        Updates the notebook with the current emotional state.
        If stability is low, injects '000000' noise into the context.
        """
        engine = self.app.emotion_engine
        state = engine.get_current_state()
        mood_str = (f"Stability: {state['stability']:.2f}, "
                    f"Valence: {state['valence']:.2f}, "
                    f"Arousal: {state['arousal']:.2f}, "
                    f"Curiosity: {state['curiosity']:.2f}, "
                    f"Trust: {state['trust']:.2f}, "
                    f"Love: {state['love']:.2f}")
        
        # Apply the 'zero' noise if stability is low
        noisy_mood = engine.apply_stability_noise(mood_str)

        # A boundary-layer floor breach queues its glitch for the next
        # mood write. Consume it here so crossing the floor always shows
        # up in the context, rather than being a log line that the
        # stochastic pass may never repeat.
        boundary = getattr(self.app, "boundary", None)
        pending = getattr(boundary, "pending_context_noise", "")
        if pending:
            noisy_mood = f"{pending} {mood_str} {pending}"
            boundary.pending_context_noise = ""
        
        # Update the notebook via the app's plugin manager (execute MemoryPlugin.update_notebook)
        self.app.plugin_manager.execute_command(
            plugin_name="MemoryPlugin",
            command="update_notebook",
            args={
                "section": "Current Mood",
                "content": f"- {noisy_mood}",
                "tags": ["mood", "preference"],
                # One line, rewritten each turn. Appending here turned the
                # section into a ticker tape of every mood the app ever had.
                "mode": "replace"
            }
        )