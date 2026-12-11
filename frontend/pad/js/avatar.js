function applyIdlePose(humanoid) {
    for (const side of ['left', 'right']) {
        const upperArm = humanoid.getNormalizedBoneNode(`${side}UpperArm`);
        const lowerArm = humanoid.getNormalizedBoneNode(`${side}LowerArm`);
        if (!upperArm || !lowerArm) continue;

        const { x, y } = lowerArm.position;
        const direction = Math.sign(x);
        const restAngle = Math.atan2(y, Math.abs(x));
        const idleAngle = -70 * Math.PI / 180;

        // The normalized arms extend in opposite X directions, so lowering them mirrors the Z rotation.
        upperArm.rotation.z += direction * (idleAngle - restAngle);
        lowerArm.rotation.z -= direction * (8 * Math.PI / 180);
    }
}

export function createPadAvatar(container, fallback) {
    let vrm;
    let audioContext;
    let analyser;
    let samples;
    let source;
    let speakingAudio;
    let mouthWeight = 0;

    function unlockAudio() {
        if (!window.AudioContext) return;
        try {
            if (!audioContext) {
                audioContext = new AudioContext();
                analyser = audioContext.createAnalyser();
                samples = new Float32Array(analyser.fftSize);
                analyser.connect(audioContext.destination);
            }
            if (audioContext.state === 'suspended') {
                audioContext.resume().catch(() => {});
            }
        } catch (error) {
            console.warn('[avatar] 口型音频初始化失败', error);
        }
    }

    window.addEventListener('pointerdown', unlockAudio, { passive: true });
    window.addEventListener('keydown', unlockAudio);

    function stopSpeaking() {
        source?.disconnect();
        source = undefined;
        speakingAudio = undefined;
        mouthWeight = 0;
        vrm?.expressionManager?.setValue('aa', 0);
    }

    function startSpeaking(audio) {
        if (speakingAudio === audio) return;
        stopSpeaking();
        if (!vrm || !analyser || audioContext.state !== 'running' || audio.paused || audio.ended) return;
        try {
            source = audioContext.createMediaElementSource(audio);
            source.connect(analyser);
            speakingAudio = audio;
        } catch (error) {
            console.warn('[avatar] 无法分析当前播报', error);
        }
    }

    function updateMouth() {
        if (!speakingAudio || speakingAudio.paused || speakingAudio.ended
            || speakingAudio.seeking || speakingAudio.readyState < HTMLMediaElement.HAVE_FUTURE_DATA) {
            mouthWeight = 0;
        } else {
            analyser.getFloatTimeDomainData(samples);
            let energy = 0;
            for (const sample of samples) energy += sample * sample;
            const rms = Math.sqrt(energy / samples.length);
            const target = Math.min(1, Math.max(0, (rms - 0.015) * 8));
            mouthWeight += (target - mouthWeight) * 0.35;
            if (target === 0 && mouthWeight < 0.01) mouthWeight = 0;
        }
        vrm.expressionManager?.setValue('aa', mouthWeight);
    }

    async function load() {
        const runtime = await import('./avatar-runtime.js');
        const { GLTFLoader, VRMLoaderPlugin, VRMUtils } = runtime;
        const loader = new GLTFLoader();
        loader.register((parser) => new VRMLoaderPlugin(parser));
        const { userData } = await loader.loadAsync(new URL('../models/xiaoban.vrm', import.meta.url).href);
        const model = userData.vrm;
        if (!model) throw new Error('无有效 VRM 模型');
        VRMUtils.rotateVRM0(model);
        applyIdlePose(model.humanoid);
        model.humanoid.update();

        const scene = new runtime.Scene();
        const camera = new runtime.PerspectiveCamera(34, 4 / 3, 0.1, 10);
        camera.position.set(0, 1.41, 1.6);
        camera.lookAt(0, 1.25, 0);
        scene.add(new runtime.HemisphereLight(0xffffff, 0xa3acbf, 2));
        const frontLight = new runtime.DirectionalLight(0xffffff, 2);
        frontLight.position.set(1, 2, 3);
        scene.add(frontLight, model.scene);

        const renderer = new runtime.WebGLRenderer({ alpha: true, antialias: true });
        renderer.setPixelRatio(Math.min(window.devicePixelRatio, 1.5));
        renderer.setSize(320, 240);
        renderer.domElement.style.display = 'block';
        renderer.domElement.style.maxWidth = '100%';
        renderer.domElement.style.height = 'auto';
        renderer.domElement.setAttribute('aria-label', '小伴的 3D 形象');
        renderer.domElement.setAttribute('role', 'img');
        container.append(renderer.domElement);

        vrm = model;
        let previousTime = performance.now();
        renderer.render(scene, camera);
        container.hidden = false;
        fallback.hidden = true;
        renderer.setAnimationLoop((now) => {
            const delta = Math.min(0.05, Math.max(0, (now - previousTime) / 1000));
            previousTime = now;
            if (container.checkVisibility?.() === false) return;
            updateMouth();
            vrm.update(delta);
            renderer.render(scene, camera);
        });
    }

    load().catch((error) => console.warn('[avatar] 3D 形象加载失败，使用静态形象', error));
    return { startSpeaking, stopSpeaking };
}
