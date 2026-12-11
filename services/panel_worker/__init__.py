"""The AI panel as a participant in a LiveKit room.

`room.PanelRoom` decides; `livekit_media.LiveKitMedia` is the only part that
touches LiveKit, so the whole behaviour runs in tests against a fake.
"""
