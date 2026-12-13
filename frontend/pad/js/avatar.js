const DEFAULT_MODEL = { file: 'xiaoban.vrm' };
const PERSONA_MODELS = new Map([
    ['vrm/granddaughter.vrm', { file: 'yoimiya.vrm' }],
    ['vrm/colleague.vrm', { file: 'jingyuan.vrm' }],
]);

const FRAME_MARGIN = 1.12;      // 取景边距：包围盒外留 12%，避免贴边裁切
const ORBIT_LIMIT = 25 * Math.PI / 180; // 拖拽环绕限角 ±25°，长者不会转晕
const WAVE_MS = 1400;           // 点按挥手回应时长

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

// 世界包围盒：runtime bundle 只导出最小集（无 Box3），用 mesh 包围盒八角手算
function computeFrame(model) {
    let minY = Infinity, maxY = -Infinity, minX = Infinity, maxX = -Infinity;
    model.scene.updateMatrixWorld(true);
    model.scene.traverse((node) => {
        if (!node.isMesh || !node.geometry) return;
        if (!node.geometry.boundingBox) node.geometry.computeBoundingBox();
        const b = node.geometry.boundingBox;
        const e = node.matrixWorld.elements;
        for (let i = 0; i < 8; i++) {
            const x = i & 1 ? b.max.x : b.min.x;
            const y = i & 2 ? b.max.y : b.min.y;
            const z = i & 4 ? b.max.z : b.min.z;
            const wx = e[0] * x + e[4] * y + e[8] * z + e[12];
            const wy = e[1] * x + e[5] * y + e[9] * z + e[13];
            if (wy < minY) minY = wy;
            if (wy > maxY) maxY = wy;
            if (wx < minX) minX = wx;
            if (wx > maxX) maxX = wx;
        }
    });
    const head = model.humanoid.getNormalizedBoneNode('head');
    return {
        minY, maxY, minX, maxX,
        height: maxY - minY,
        width: Math.max(0.2, maxX - minX),
        headY: head ? head.matrixWorld.elements[13] : maxY,
    };
}

const LIFE_BONES = ['spine', 'hips', 'neck', 'leftUpperArm', 'rightUpperArm', 'leftLowerArm', 'rightLowerArm'];

function captureBaseRotations(humanoid) {
    const base = {};
    for (const name of LIFE_BONES) {
        const bone = humanoid.getNormalizedBoneNode(name);
        if (bone) base[name] = { x: bone.rotation.x, y: bone.rotation.y, z: bone.rotation.z };
    }
    const rightArm = humanoid.getNormalizedBoneNode('rightUpperArm');
    base.dirRight = rightArm ? (Math.sign(rightArm.position.x) || 1) : 1;
    return base;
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

    // ---- P0 取景 / P1 活体 状态 ----
    let ctx = null;
    let frame = null;          // 当前模型世界包围盒
    let base = null;           // idle 姿势后的骨骼基准旋转（活体动作叠加在其上）
    let dist = 1.6;            // 相机到模型平面距离（按包围盒反推）
    let targetY = 1.25;        // 取景中心高度
    let yaw = 0, yawTarget = 0;
    let drag = null;
    let wave = null;
    let blinkNext = 2;
    let blinkPhase = -1;
    const reducedMotion = window.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches ?? false;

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

    // ---- P0：按包围盒反推相机距离，换模/resize 都重算 ----
    function fitCamera(camera) {
        if (!frame) return;
        const tanHalf = Math.tan((camera.fov / 2) * Math.PI / 180);
        const aspect = camera.aspect || 4 / 3;
        const needV = (frame.height * FRAME_MARGIN / 2) / tanHalf;
        const needH = (frame.width * FRAME_MARGIN / 2) / (tanHalf * aspect);
        dist = Math.max(needV, needH, 0.8);
        targetY = (frame.minY + frame.maxY) / 2 + frame.height * 0.02;
        applyOrbit(camera);
        const half = tanHalf * dist;
        if (frame.maxY > targetY + half + 1e-3 || frame.minY < targetY - half - 1e-3) {
            console.warn('[avatar] 取景仍裁切模型，检查包围盒', activeModel?.file, frame);
        }
    }

    function applyOrbit(camera) {
        camera.position.set(Math.sin(yaw) * dist, targetY + dist * 0.06, Math.cos(yaw) * dist);
        camera.lookAt(0, targetY, 0);
        camera.updateMatrixWorld();
    }

    async function applySize() {
        const c = ctx || await renderContext;
        const w = container.clientWidth, h = container.clientHeight;
        if (!w || !h) return;
        c.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
        c.renderer.setSize(w, h, false);
        c.camera.aspect = w / h;
        fitCamera(c.camera);
    }

    // ---- P1：眨眼 / 呼吸 / 重心 / 说话点头 / 挥手 ----
    function updateLife(delta, t) {
        if (!vrm || !base) return;
        const expressions = vrm.expressionManager;
        if (expressions?.getExpression('blink')) {
            if (blinkPhase < 0 && t >= blinkNext) {
                blinkPhase = 0;
                blinkNext = t + 2.4 + Math.random() * 3.6;
            }
            if (blinkPhase >= 0) {
                blinkPhase += delta;
                const w = blinkPhase < 0.07 ? blinkPhase / 0.07
                    : blinkPhase < 0.14 ? 1 - (blinkPhase - 0.07) / 0.07 : 0;
                if (blinkPhase >= 0.14) blinkPhase = -1;
                expressions.setValue('blink', w);
            }
        }
        const amp = reducedMotion ? 0 : 1;
        const speak = mouthWeight;
        const set = (name, fn) => {
            const bone = vrm.humanoid.getNormalizedBoneNode(name);
            const b = base[name];
            if (bone && b) fn(bone, b);
        };
        set('spine', (bone, b) => { bone.rotation.x = b.x + Math.sin(t * 1.15) * 0.02 * amp * (1 + 0.5 * speak); });
        set('hips', (bone, b) => { bone.rotation.z = b.z + Math.sin(t * 0.33) * 0.012 * amp; });
        // 点头放 neck：head 被 lookAt 解算器占用
        set('neck', (bone, b) => { bone.rotation.x = b.x + Math.sin(t * 6.5) * 0.03 * speak * amp; });
        if (wave) {
            const p = (performance.now() - wave.t0) / WAVE_MS;
            if (p >= 1) {
                wave = null;
                set('rightUpperArm', (bone, b) => { bone.rotation.z = b.z; });
                set('rightLowerArm', (bone, b) => { bone.rotation.z = b.z; });
            } else {
                const env = Math.sin(Math.PI * p);
                const d = base.dirRight;
                set('rightUpperArm', (bone, b) => { bone.rotation.z = b.z + d * 1.5 * env; });
                set('rightLowerArm', (bone, b) => { bone.rotation.z = b.z - d * (0.35 + 0.45 * Math.sin(p * Math.PI * 6)) * env; });
            }
        }
    }

    async function setupRenderer() {
        const runtime = await import('./avatar-runtime.js');
        const { GLTFLoader, VRMLoaderPlugin, VRMUtils } = runtime;
        const loader = new GLTFLoader();
        loader.register((parser) => new VRMLoaderPlugin(parser));

        const scene = new runtime.Scene();
        const camera = new runtime.PerspectiveCamera(34, 4 / 3, 0.1, 30);
        scene.add(new runtime.HemisphereLight(0xffffff, 0xa3acbf, 2));
        const frontLight = new runtime.DirectionalLight(0xffffff, 2);
        frontLight.position.set(1, 2, 3);
        scene.add(frontLight);

        const renderer = new runtime.WebGLRenderer({ alpha: true, antialias: true });
        renderer.domElement.style.display = 'block';
        renderer.domElement.setAttribute('aria-label', '陪伴数字人的 3D 形象');
        renderer.domElement.setAttribute('role', 'img');
        container.append(renderer.domElement);

        // P1 轻交互：限角拖拽环绕；轻点（位移小、时间短）= 挥手回应
        const el = renderer.domElement;
        el.style.touchAction = 'none';
        el.addEventListener('pointerdown', (ev) => {
            drag = { x: ev.clientX, t0: performance.now(), yaw0: yawTarget, moved: false };
            try {
                el.setPointerCapture?.(ev.pointerId);
            } catch {
                /* 合成事件/无效指针 id：不中断拖拽与点按 */
            }
        });
        el.addEventListener('pointermove', (ev) => {
            if (!drag) return;
            const dx = ev.clientX - drag.x;
            if (Math.abs(dx) > 6) drag.moved = true;
            yawTarget = Math.max(-ORBIT_LIMIT, Math.min(ORBIT_LIMIT, drag.yaw0 + dx * 0.005));
        });
        el.addEventListener('pointerup', (ev) => {
            if (!drag) return;
            const quick = performance.now() - drag.t0 < 350;
            if (!drag.moved && quick) wave = { t0: performance.now() };
            drag = null;
            el.releasePointerCapture?.(ev.pointerId);
        });
        el.addEventListener('pointercancel', () => { drag = null; });

        let previousTime = performance.now();
        renderer.setAnimationLoop((now) => {
            const delta = Math.min(0.05, Math.max(0, (now - previousTime) / 1000));
            previousTime = now;
            if (renderPaused || !vrm || container.checkVisibility?.() === false) return;
            const t = now / 1000;
            updateMouth();
            updateLife(delta, t);
            if (Math.abs(yawTarget - yaw) > 1e-4) {
                yaw += (yawTarget - yaw) * Math.min(1, delta * 10);
                applyOrbit(camera);
            }
            vrm.update(delta);
            renderer.render(scene, camera);
        });
        return { loader, VRMUtils, scene, camera, renderer };
    }

    const renderContext = setupRenderer().then((c) => {
        ctx = c;
        applySize();
        return c;
    });
    // 容器尺寸变化（大字模式/夜間/转屏/布局）→ 重设缓冲与 aspect，杜绝拉伸糊
    new ResizeObserver(() => { applySize(); }).observe(container);

    function clearModel({ scene, VRMUtils }) {
        if (!vrm) return;
        scene.remove(vrm.scene);
        VRMUtils.deepDispose(vrm.scene);
        vrm = undefined;
        setMouth = undefined;
        activeModel = undefined;
        frame = undefined;
        base = undefined;
        wave = null;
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
        frame = computeFrame(model);
        base = captureBaseRotations(model.humanoid);
        if (model.lookAt) model.lookAt.target = camera; // 视线跟随相机：环绕时她也看着您
        fitCamera(camera);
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

    // 取景回归探针用：包围盒 / 视锥覆盖 / 头骨是否在画面内
    function framingDebug() {
        if (!frame) return { file: activeModel?.file || null, loaded: false };
        const half = Math.tan(17 * Math.PI / 180) * dist;
        const top = targetY + half, bottom = targetY - half;
        return {
            file: activeModel?.file, loaded: true,
            box: { minY: +frame.minY.toFixed(3), maxY: +frame.maxY.toFixed(3), width: +frame.width.toFixed(3) },
            headY: +frame.headY.toFixed(3),
            dist: +dist.toFixed(3), targetY: +targetY.toFixed(3),
            frustumTop: +top.toFixed(3), frustumBottom: +bottom.toFixed(3),
            headInside: frame.headY <= top && frame.headY >= bottom,
            fullInside: frame.maxY <= top + 1e-3 && frame.minY >= bottom - 1e-3,
            waving: !!wave, blinking: blinkPhase >= 0,
            yawDeg: +(yaw * 180 / Math.PI).toFixed(1),
        };
    }

    setModel(null);
    const api = {
        setModel, startSpeaking, stopSpeaking, startPseudo,
        // 语音唤醒等无指针手势的场景也尝试解锁音频上下文（kiosk 建议另配自动播放白名单）
        unlock: unlockAudio,
        // 页面切到后台时暂停 3D 渲染（省电、防长时间挂机发热），回到前台再继续
        setPaused(v) { renderPaused = !!v; },
        framingDebug,
    };
    // QA/回归探针把手：挂在容器上，不污染 window
    container.__padAvatar = api;
    return api;
}