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
                    f"Trust: {state['trust']:.2f}")
        
        # Apply the 'zero' noise if stability is low
        noisy_mood = engine.apply_stability_noise(mood_str)
        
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