const DEFAULT_MODEL = { file: 'xiaoban.vrm' };
const PERSONA_MODELS = new Map([
    ['vrm/granddaughter.vrm', { file: 'yoimiya.vrm' }],
    ['vrm/colleague.vrm', { file: 'jingyuan.vrm' }],
]);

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

function getMouthDriver(model, mouthMorph) {
    const expressions = model.expressionManager;
    if (expressions?.getExpression('aa')) {
        return (weight) => expressions.setValue('aa', weight);
    }
    if (!mouthMorph) return null;

    // Some VRM 0.x assets contain mouth morphs without registering an expression preset.
    const bindings = [];
    model.scene.traverse((node) => {
        const index = node.morphTargetDictionary?.[mouthMorph];
        if (index !== undefined && node.morphTargetInfluences) {
            bindings.push({ weights: node.morphTargetInfluences, index });
        }
    });
    if (bindings.length === 0) return null;
    return (weight) => {
        for (const { weights, index } of bindings) weights[index] = weight;
    };
}

export function createPadAvatar(container, fallback) {
    let vrm;
    let setMouth;
    let activeModel;
    let requestedModel;
    let loadVersion = 0;
    let audioContext;
    let analyser;
    let samples;
    let source;
    let speakingAudio;
    let mouthWeight = 0;
    let pseudoSpeaking = false; // 本地 speechSynthesis 兜底：无法接分析器，用节奏驱动近似口型
    let renderPaused = false;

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
        pseudoSpeaking = false;
        mouthWeight = 0;
        setMouth?.(0);
    }

    // 本地合成兜底口型：speechSynthesis 的音频进不了 WebAudio 分析器，
    // 用双正弦节奏模拟说话开合，至少不是「蜡像念经」
    function startPseudo() {
        stopSpeaking();
        pseudoSpeaking = true;
    }

    function startSpeaking(audio) {
        if (speakingAudio === audio) return;
        stopSpeaking();
        if (!analyser || audioContext.state !== 'running' || audio.paused || audio.ended) return;
        try {
            source = audioContext.createMediaElementSource(audio);
            source.connect(analyser);
            speakingAudio = audio;
        } catch (error) {
            console.warn('[avatar] 无法分析当前播报', error);
        }
    }

    function updateMouth() {
        if (pseudoSpeaking) {
            const t = performance.now() / 1000;
            const syllable = Math.sin(t * 9.5) * 0.6 + Math.sin(t * 3.1) * 0.4;
            const target = syllable > -0.2 ? 0.75 : 0.1;
            mouthWeight += (target - mouthWeight) * 0.35;
        } else if (!speakingAudio || speakingAudio.paused || speakingAudio.ended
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
        setMouth?.(mouthWeight);
    }

    async function setupRenderer() {
        const runtime = await import('./avatar-runtime.js');
        const { GLTFLoader, VRMLoaderPlugin, VRMUtils } = runtime;
        const loader = new GLTFLoader();
        loader.register((parser) => new VRMLoaderPlugin(parser));

        const scene = new runtime.Scene();
        const camera = new runtime.PerspectiveCamera(34, 4 / 3, 0.1, 10);
        camera.position.set(0, 1.41, 1.6);
        camera.lookAt(0, 1.25, 0);
        scene.add(new runtime.HemisphereLight(0xffffff, 0xa3acbf, 2));
        const frontLight = new runtime.DirectionalLight(0xffffff, 2);
        frontLight.position.set(1, 2, 3);
        scene.add(frontLight);

        const renderer = new runtime.WebGLRenderer({ alpha: true, antialias: true });
        renderer.setPixelRatio(Math.min(window.devicePixelRatio, 1.5));
        renderer.setSize(320, 240);
        renderer.domElement.style.display = 'block';
        renderer.domElement.style.maxWidth = '100%';
        renderer.domElement.style.height = 'auto';
        renderer.domElement.setAttribute('aria-label', '陪伴数字人的 3D 形象');
        renderer.domElement.setAttribute('role', 'img');
        container.append(renderer.domElement);

        let previousTime = performance.now();
        renderer.setAnimationLoop((now) => {
            const delta = Math.min(0.05, Math.max(0, (now - previousTime) / 1000));
            previousTime = now;
            if (renderPaused || !vrm || container.checkVisibility?.() === false) return;
            updateMouth();
            vrm.update(delta);
            renderer.render(scene, camera);
        });
        return { loader, VRMUtils, scene, camera, renderer };
    }

    const renderContext = setupRenderer();

    function clearModel({ scene, VRMUtils }) {
        if (!vrm) return;
        scene.remove(vrm.scene);
        VRMUtils.deepDispose(vrm.scene);
        vrm = undefined;
        setMouth = undefined;
        activeModel = undefined;
    }

    async function loadModel(config, version, context) {
        const { loader, VRMUtils, scene, renderer, camera } = context;
        const url = new URL(`../models/${config.file}`, import.meta.url);
        const gltf = await loader.loadAsync(url.href);
        const model = gltf.userData.vrm;
        if (version !== loadVersion || !model) {
            VRMUtils.deepDispose(gltf.scene);
            if (version === loadVersion) throw new Error('无有效 VRM 模型');
            return;
        }

        VRMUtils.rotateVRM0(model);
        applyIdlePose(model.humanoid);
        model.humanoid.update();
        setMouth = getMouthDriver(model, config.mouthMorph);
        setMouth?.(0);
        vrm = model;
        activeModel = config;
        scene.add(model.scene);
        renderer.render(scene, camera);
        container.hidden = false;
        fallback.hidden = true;
    }

    async function setModel(vrmRef) {
        const config = PERSONA_MODELS.get(vrmRef) ?? DEFAULT_MODEL;
        if (config === requestedModel) return;
        requestedModel = config;
        const version = ++loadVersion;
        const alreadyActive = config === activeModel;
        container.hidden = !alreadyActive;
        fallback.hidden = alreadyActive;
        if (alreadyActive) return;

        try {
            const context = await renderContext;
            if (version !== loadVersion) return;
            clearModel(context);
            try {
                await loadModel(config, version, context);
            } catch (error) {
                if (version !== loadVersion) return;
                if (config === DEFAULT_MODEL) throw error;
                console.warn('[avatar] 人设模型加载失败，回退默认形象', error);
                await loadModel(DEFAULT_MODEL, version, context);
            }
        } catch (error) {
            if (version === loadVersion) console.warn('[avatar] 3D 形象加载失败，使用静态形象', error);
        }
    }

    setModel(null);
    return {
        setModel, startSpeaking, stopSpeaking, startPseudo,
        // 语音唤醒等无指针手势的场景也尝试解锁音频上下文（kiosk 建议另配自动播放白名单）
        unlock: unlockAudio,
        // 页面切到后台时暂停 3D 渲染（省电、防长时间挂机发热），回到前台再继续
        setPaused(v) { renderPaused = !!v; },
    };
}
