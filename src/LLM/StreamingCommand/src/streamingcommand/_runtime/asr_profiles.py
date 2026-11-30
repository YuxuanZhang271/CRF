"""Lightweight profile identities shared by the server and launchers."""
YUE_PROFILE = 'v20-yue-recognition'
WATER_CONTRAST_PROFILE = 'v21-water-contrast'
WATER_COMMAND_PROFILE = 'v22-water-command'
ENGLISH_POSITION_PROFILE = 'v23-english-audio-position'
GLOBAL_POSITION_PROFILE = 'v24-global-audio-position'
COMPACT_LORA_PROFILE = 'v25-compact-lora'
YUE_RECOGNITION_PROFILES = (
    YUE_PROFILE, WATER_CONTRAST_PROFILE, WATER_COMMAND_PROFILE,
    ENGLISH_POSITION_PROFILE, GLOBAL_POSITION_PROFILE, COMPACT_LORA_PROFILE,
)

ASR_PROFILE_VERSIONS = {
    COMPACT_LORA_PROFILE: 'fusion75-pause360-compact-lora-20261130',
    GLOBAL_POSITION_PROFILE: 'fusion75-pause360-global-audio-position-20261127',
    ENGLISH_POSITION_PROFILE: 'fusion75-pause360-english-audio-position-20261127',
    WATER_COMMAND_PROFILE: 'fusion75-pause360-water-command-20261127',
    WATER_CONTRAST_PROFILE: 'fusion75-pause360-water-contrast-20261127',
    YUE_PROFILE: 'fusion75-pause360-yue-recognition-20261123',
    'v19-yue-pause-closure': 'fusion75-pause360-closure-20261123',
    'v18-yue-mixed-pause': 'fusion75-mixed-pause360-20261123',
    'v15-canto-commit': 'v12-fusion75-endpoint380-20261115',
    'v17-yue-precision': 'fusion75-classifier20-endpoint380-20261117',
    'v15': 'v15-supported-margins-v3',
    'v15-realtime': 'v15-acoustic-lid-prefix-20261021r4',
    'v15-continuity': 'v15-short-acoustic-continuity-20261022r7',
    'v15-temporal': 'v15-temporal-acoustic-consensus-20261022r8',
    'v15-temporal-stream': 'v15-parallel-language-stream-20261023r15',
    'v15-speech-aware': 'v15-shared-asr-20261023r17',
    'v15-speech-aware-dual': 'v15-acoustic-speech-evidence-20261023r16',
    'legacy': 'asr-repair-v1-hint800',
}
ASR_PROFILES = tuple(ASR_PROFILE_VERSIONS)
