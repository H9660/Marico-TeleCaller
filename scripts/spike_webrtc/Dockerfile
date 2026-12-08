# Spike S4 only: Pipecat SmallWebRTC on Linux. Smart App Control on the Windows dev machine
# blocks aiortc's SRTP binding and Pipecat's resampler, so the spike runs in a container.
FROM python:3.12-slim
RUN pip install --no-cache-dir "pipecat-ai[webrtc]==1.18.0" "uvicorn>=0.30" "fastapi>=0.115"
WORKDIR /spike
COPY pipecat_echo.py client.html ./
EXPOSE 7860
CMD ["python", "pipecat_echo.py", "--host", "0.0.0.0", "--port", "7860"]
