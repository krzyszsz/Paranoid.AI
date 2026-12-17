# Export a regular, user-owned application directory. No code runs at this step.
FROM scratch
COPY compose.yaml compose.nvidia.yaml Dockerfile .dockerignore .gitignore LICENSE ./
COPY docker /docker
COPY frontend /frontend
COPY paranoid_ai /paranoid_ai
COPY feedback_agent /feedback_agent
COPY docs/demo.mp4 docs/demo.webm docs/demo.vtt docs/preview.png docs/player.css docs/index.html /docs/
COPY data/.gitkeep /data/
