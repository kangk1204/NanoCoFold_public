/* Mol* 5.12.0, local assets and saved coordinates only. */
"use strict";
window.NanoCoFoldResultViewer = class NanoCoFoldResultViewer {
  // A read-only textarea may scroll the page instead of moving the caret.
  // Keep native copy shortcuts and the fixed end of a backwards selection.
  static moveSequenceCaret(input, event) {
    const key = event.key, size = input.value.length;
    if (!size || event.altKey || event.ctrlKey || event.metaKey || event.isComposing || event.defaultPrevented) return;
    const left = key === "ArrowLeft" || key === "ArrowUp";
    if (!left && !["ArrowRight", "ArrowDown", "Home", "End"].includes(key)) return;
    event.preventDefault();
    const {selectionStart: start, selectionEnd: end, selectionDirection} = input;
    const backwards = selectionDirection === "backward";
    const anchor = backwards ? end : start, caret = backwards ? start : end;
    let next;
    if (key === "Home") next = 0;
    else if (key === "End") next = size;
    else if (!event.shiftKey && start !== end) next = left ? start : end;
    else next = caret + (left ? -1 : 1);
    if (event.shiftKey) {
      next = Math.max(0, Math.min(size, next));
      input.setSelectionRange(Math.min(anchor, next), Math.max(anchor, next), next < anchor ? "backward" : "forward");
    } else {
      next = Math.max(0, Math.min(size - 1, next));
      input.setSelectionRange(next, next);
    }
  }
  static sequenceResidues(sequence, data) {
    const empty = Array.from(sequence || "", () => null);
    if (!sequence || !/^[ACDEFGHIKLMNPQRSTVWY]+$/.test(sequence)) return empty;
    const chain = (Array.isArray(data?.chains) ? data.chains : []).find(c => c?.id === data.binder_chain && c.role === "binder");
    if (!Array.isArray(chain?.residues) || !chain.residues.length) return empty;
    const codes = {ALA:"A",ARG:"R",ASN:"N",ASP:"D",CYS:"C",GLN:"Q",GLU:"E",GLY:"G",HIS:"H",ILE:"I",LEU:"L",LYS:"K",MET:"M",PHE:"F",PRO:"P",SER:"S",THR:"T",TRP:"W",TYR:"Y",VAL:"V"};
    const residues = chain.residues, letters = residues.map(r => codes[r?.name]);
    if (letters.some(x => !x) || residues.some(r => typeof r?.label !== "string" || !r.label.startsWith(chain.id + ":")) || new Set(residues.map(r => r.label)).size !== residues.length) return empty;
    // Match sequence order, not author residue numbers (which can contain gaps
    // and insertion codes). Only uniquely placed observed residues are linked.
    const first = [], last = []; let position = -1;
    for (const letter of letters) {
      position = sequence.indexOf(letter, position + 1);
      if (position < 0) return empty;
      first.push(position);
    }
    position = sequence.length;
    for (let i = letters.length - 1; i >= 0; i--) {
      position = sequence.lastIndexOf(letters[i], position - 1);
      if (position < 0) return empty;
      last[i] = position;
    }
    first.forEach((index, i) => { if (index === last[i]) empty[index] = residues[i].label; });
    return empty;
  }
  async focusSequence(sequence, start, end) {
    const request = this.sequenceFocusRequest = (this.sequenceFocusRequest || 0) + 1;
    if (!Number.isInteger(start) || !Number.isInteger(end) || start < 0 || end <= start || end > sequence.length)
      throw Error(this.text("아미노산을 클릭하거나 구간을 선택하세요.", "Click an amino acid or select a range."));
    const labels = NanoCoFoldResultViewer.sequenceResidues(sequence, this.data).slice(start, end);
    if (labels.some(label => !label))
      throw Error(this.text("선택 구간의 구조 좌표를 정확히 연결할 수 없습니다. 다른 잔기를 선택하세요.", "The selected range cannot be mapped to saved coordinates. Select another residue."));
    await this.layers({...this.activeLayers, binder: true});
    if (this.disposed || request !== this.sequenceFocusRequest) return null;
    await this.focus(labels, {minRadius: 10, extraRadius: 5});
    return this.disposed || request !== this.sequenceFocusRequest ? null : labels;
  }
  static async create(host, data, onPick, onProgress = () => {}) {
    onProgress("viewer");
    const viewer = await molstar.Viewer.create(host, {
      extensions: [], layoutIsExpanded: false, layoutShowControls: true,
      layoutShowRemoteState: false, layoutShowSequence: true, layoutShowLog: false,
      layoutShowLeftPanel: false, collapseRightPanel: true, viewportShowExpand: false,
      viewportShowToggleFullscreen: false, viewportShowControls: true,
      viewportShowSelectionMode: true, viewportShowAnimation: false,
      viewportFocusBehavior: "disabled",
      volumeStreamingDisabled: true, viewportBackgroundColor: "#ffffff",
    });
    const result = new NanoCoFoldResultViewer(viewer, data);
    try {
      onProgress("coordinates");
      result.structure = await result.load(data.content, data.format, () => result.text("예측 복합체", "Predicted complex"));
      result.addCoordinateChains();
      onProgress("layers");
      if (!result.displayChains.length)
        await result.component(result.structure, {}, "unclassified", () => result.text("좌표", "Coordinates"), 0x909ea9, "ball-and-stick");
      for (const chain of result.displayChains)
        await result.component(result.structure, {auth_asym_id: chain.id}, chain.unclassified ? "unclassified" : chain.role,
          () => chain.unclassified ? result.text("좌표 · {0}", "Coordinates · {0}", chain.id) : result.text("체인 {0} · {1}", "Chain {0} · {1}", chain.id, result.roleLabel(chain.role)),
          chain.role === "target" ? 0x3b82b2 : chain.role === "binder" ? 0xd79a2b : 0x909ea9,
          chain.unclassified || chain.residues.length < 4 ? "ball-and-stick" : "cartoon");
      for (const [key, labels, color, type] of [
        ["hotspots", data.hotspots || [], 0xcf446b, "ball-and-stick"],
        ["contacts", (data.contacts || []).flatMap(p => [p.a, p.b]), 0x16a092, "ball-and-stick"],
        ["clashes", (data.clashes || []).flatMap(p => [p.a, p.b]), 0xd83a31, "ball-and-stick"],
      ]) if (labels.length)
        result.optionalLayers.set(key, () => result.component(result.structure, result.schema(labels), key, () => result.layerLabel(key), color, type));
      const cdrColors = {CDR1: 0x4376d7, CDR2: 0x199a74, CDR3: 0xb750a5};
      const loadedCdr = new Set();
      result.optionalLayers.set("cdr", async () => {
        for (const [name, region] of Object.entries(data.cdr?.ranges || {})) {
          if (result.disposed) return;
          if (loadedCdr.has(name)) continue;
          await result.component(result.structure, result.schema(region.labels), "cdr", name, cdrColors[name], "cartoon");
          loadedCdr.add(name);
        }
      });
      if (data.reference?.available) {
        let reference;
        result.optionalLayers.set("reference", async () => {
          reference ||= await result.load(data.reference.content, data.reference.format, () => result.text("입력 참조 · 표적 Cα 정렬", "Input reference · target Cα alignment"));
          if (!result.disposed)
            await result.component(reference, {}, "reference", () => result.text("저장된 입력 좌표", "Saved input coordinates"), 0x697582, "cartoon", 0.35);
        });
      }
      viewer.subscribe(viewer.plugin.behaviors.interaction.click, event => {
        if (result.disposed) return;
        const location = result.location(event.current?.loci);
        if (location) onPick(location);
      });
      onProgress("display");
      await result.display({sequence: false, residues: false});
      await result.fit();
      result.observeResize(host);
      return result;
    } catch (error) { result.dispose(); throw error; }
  }
  constructor(viewer, data) {
    this.viewer = viewer; this.data = data; this.representations = new Map();
    // Presentation metadata is optional in older saved reports. Keep the
    // original payload/coordinate identity untouched; these copies describe
    // only how to draw existing coordinates, never scientific chain roles.
    const recorded = Array.isArray(data.chains) ? data.chains : [];
    this.displayChains = recorded.filter(chain => chain && typeof chain.id === "string").map(chain => ({
      ...chain, residues: Array.isArray(chain.residues) ? chain.residues : [],
      role: ["target", "binder", "context"].includes(chain.role) ? chain.role : "context",
      unclassified: !["target", "binder", "context"].includes(chain.role),
    }));
    this.metadataIncomplete = !recorded.length || recorded.length !== this.displayChains.length ||
      this.displayChains.some(chain => chain.unclassified) || recorded.some(chain => !Array.isArray(chain?.residues));
    this.disposed = false; this.pending = Promise.resolve();
    this.labelBindings = [];
    this.watchLanguage();
    this.activeLayers = {target: true, binder: true, context: true};
    this.optionalLayers = new Map(); this.loadedOptionalLayers = new Set();
    this.displayOptions = {sequence: false, residues: false};
    this.residuesCreated = false;
    this.cameraFocusLabels = null;
  }
  text(ko, en, ...args) {
    // Resolve at display time so both the standalone I18N engine and Site's
    // document language can change without replacing saved coordinate data.
    const engine = typeof I18N === "undefined" ? null : I18N;
    const language = engine?.language || (typeof document !== "undefined" ? document.documentElement?.lang : "en");
    if (engine?.format && engine?.value) {
      const rendered = engine.value(engine.format(ko, args));
      if (language === "ko" || !/[가-힣]/.test(rendered.replace(/\{\d+\}/g, ""))) return rendered;
    }
    return (language === "ko" ? ko : en).replace(/\{(\d+)\}/g, (_key, index) => String(args[Number(index)] ?? ""));
  }
  trackLabel(selector, label) {
    if (typeof label === "function") this.labelBindings.push({selector, label});
  }
  watchLanguage() {
    this.languageChanged = () => { this.refreshLabels().catch(error => { this.labelError = error; }); };
    if (typeof document !== "undefined") {
      document.addEventListener?.("nanocofold:language", this.languageChanged);
      if (typeof MutationObserver !== "undefined" && document.documentElement) {
        this.languageObserver = new MutationObserver(this.languageChanged);
        this.languageObserver.observe(document.documentElement, {attributes:true, attributeFilter:["lang"]});
      }
    }
  }
  refreshLabels() {
    this.pending = this.pending.catch(() => {}).then(async () => {
      if (this.disposed || !this.labelBindings.length) return;
      const update = this.viewer.plugin.state.data.build();
      for (const {selector, label} of this.labelBindings)
        update.to(selector).update(params => ({...params, label:label()}));
      await update.commit();
    });
    return this.pending;
  }
  roleLabel(role) {
    return role === "target" ? this.text("표적", "target") : role === "binder" ? this.text("파트너", "binder") : this.text("주변 체인", "context");
  }
  layerLabel(layer) {
    return layer === "hotspots" ? this.text("결합 부위", "binding site") : layer === "contacts" ? this.text("접촉", "contacts") : this.text("충돌", "clashes");
  }
  addCoordinateChains() {
    // MolStar's parsed author chain IDs are coordinate labels, not inferred
    // target/binder assignments or residue/PAE correspondences.
    const recorded = new Set(this.displayChains.map(chain => chain.id));
    for (const model of this.structure.obj.data.models || []) {
      const ids = model.atomicHierarchy?.chains?.auth_asym_id;
      if (!ids) continue;
      for (let index = 0; index < ids.rowCount; index++) {
        const id = ids.value(index);
        if (typeof id !== "string" || recorded.has(id)) continue;
        this.displayChains.push({id, role:"context", residues:[], unclassified:true});
        this.metadataIncomplete = true;
        recorded.add(id);
      }
    }
  }
  async load(content, format, label) {
    const plugin = this.viewer.plugin;
    const raw = await plugin.builders.data.rawData({data: content, label:typeof label === "function" ? label() : label});
    this.trackLabel(raw, label);
    const trajectory = await plugin.builders.structure.parseTrajectory(raw, format === "cif" ? "mmcif" : "pdb");
    const model = await plugin.builders.structure.createModel(trajectory);
    return plugin.builders.structure.createStructure(model, {name: "model", params: {}});
  }
  schema(labels, atom) {
    return {items: [...new Set(labels || [])].map(label => {
      const m = String(label).match(/^([^:]+):(-?\d+)([A-Za-z]?)$/);
      if (!m) throw Error(this.text("잔기 번호 형식 오류: {0}", "Invalid residue label: {0}", label));
      const residue = this.displayChains.find(c => c.id === m[1])?.residues.find(r => r.label === label);
      const atomId = atom && residue?.atom_ids?.[atom];
      return {auth_asym_id: m[1], auth_seq_id: Number(m[2]), pdbx_PDB_ins_code: m[3] || "",
        ...(atom ? {auth_atom_id: atom, ...(atomId != null ? {atom_id: atomId} : {})} : {})};
    })};
  }
  async component(structure, schema, key, label, color, type, alpha = 1, sizeFactor) {
    const {StructureElement} = molstar.lib.structure, plugin = this.viewer.plugin;
    const loci = StructureElement.Loci.fromSchema(structure.obj.data, schema);
    if (StructureElement.Loci.isEmpty(loci)) return;
    const component = await plugin.builders.structure.tryCreateComponent(structure, {
      type: {name: "bundle", params: StructureElement.Bundle.fromLoci(loci)}, nullIfEmpty: true, label:typeof label === "function" ? label() : label,
    }, `result-${key}-${this.representations.get(key)?.length || 0}`);
    if (!component) return;
    this.trackLabel(component, label);
    const repr = await plugin.builders.structure.representation.addRepresentation(component, {
      type, color: "uniform", colorParams: {value: color}, typeParams: sizeFactor == null ? {alpha} : {alpha, sizeFactor},
    });
    if (!this.representations.has(key)) this.representations.set(key, []);
    this.representations.get(key).push(repr);
  }
  enqueue(operation) {
    this.pending = this.pending.catch(() => {}).then(() => this.disposed ? undefined : operation());
    return this.pending;
  }
  layers(active) {
    return this.enqueue(async () => {
      this.activeLayers = {...active};
      await this.ensureOptionalLayers();
      this.applyVisibility();
    });
  }
  async ensureOptionalLayers() {
    // Saved overlays remain intact, but hidden geometry must not hold basic
    // readiness. Queue creation with display/layer changes so a rapid toggle
    // cannot create duplicate representations or report readiness too early.
    for (const [key, create] of this.optionalLayers) {
      if (this.disposed) return;
      const atoms = ["hotspots", "contacts", "clashes"].includes(key);
      if (!this.activeLayers[key] || (atoms && !this.displayOptions.residues) || this.loadedOptionalLayers.has(key)) continue;
      await create();
      if (!this.disposed) this.loadedOptionalLayers.add(key);
    }
  }
  applyVisibility() {
    if (this.disposed) return;
    for (const [key, reprs] of this.representations) {
      const role = key.startsWith("residues-") ? key.slice(9) : key;
      const atoms = key.startsWith("residues-") || ["hotspots", "contacts", "clashes"].includes(key);
      // Unknown coordinate roles must stay visible even when a saved report
      // hides known context chains. Neutral display is not a role assignment.
      const visible = (role === "unclassified" || !!this.activeLayers[role]) && (!atoms || this.displayOptions.residues);
      for (const repr of reprs)
        this.viewer.plugin.state.data.updateCellState(repr.ref, {isHidden: !visible});
    }
  }
  display(options) {
    return this.enqueue(async () => {
      this.displayOptions = {sequence: options.sequence === true, residues: options.residues === true};
      const plugin = this.viewer.plugin;
      plugin.layout.setProps({regionState: {...plugin.layout.state.regionState,
        top: this.displayOptions.sequence ? "full" : "hidden"}});
      this.viewer.handleResize();
      if (this.displayOptions.residues && !this.residuesCreated) {
        for (const chain of this.displayChains) {
          if (this.disposed) return;
          if (chain.unclassified) continue; // Already drawn as neutral atoms.
          await this.component(this.structure, {auth_asym_id: chain.id}, `residues-${chain.role}`,
            () => this.text("체인 {0} · 잔기/곁사슬", "Chain {0} · residues/side chains", chain.id), chain.role === "target" ? 0x3b82b2 : chain.role === "binder" ? 0xd79a2b : 0x909ea9,
            "ball-and-stick");
        }
        this.residuesCreated = true;
      }
      await this.ensureOptionalLayers();
      this.applyVisibility();
    });
  }
  clearSelection() {
    return this.enqueue(() => {
      const plugin = this.viewer.plugin;
      plugin.managers.interactivity.lociSelects.deselectAll();
      plugin.managers.interactivity.lociHighlights.clearHighlights();
      plugin.managers.structure.focus.clear();
      this.selectedLabels = [];
    });
  }
  loci(labels, atom) {
    const {StructureElement} = molstar.lib.structure;
    const loci = StructureElement.Loci.fromSchema(this.structure.obj.data, this.schema(labels, atom));
    if (StructureElement.Loci.isEmpty(loci)) throw Error(this.text("선택한 잔기·원자가 구조에 없습니다", "The selected residue or atom is absent from the structure"));
    return loci;
  }
  focus(labels, options = {}) {
    return this.enqueue(() => {
      const plugin = this.viewer.plugin, loci = this.loci(labels);
      plugin.managers.interactivity.lociSelects.deselectAll();
      plugin.managers.interactivity.lociSelects.select({loci});
      plugin.managers.camera.focusLoci(loci, {...options, ...(window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ? {durationMs:0} : {})});
      this.selectedLabels = [...labels];
      this.cameraFocusLabels = [...labels];
    });
  }
  distance(a, b, atomA = "CA", atomB = "CA") {
    return this.enqueue(async () => {
      const lociA = this.loci([a], atomA), lociB = this.loci([b], atomB);
      await this.viewer.plugin.managers.structure.measurement.addDistance(lociA, lociB, {
        labelParams: {textSize: 0.7},
      });
      this.lastMeasurement = {a, b, atomA, atomB};
    });
  }
  location(loci) {
    const {StructureElement, StructureProperties, Bond} = molstar.lib.structure;
    if (loci?.kind === "bond-loci") loci = Bond.toStructureElementLoci(loci);
    if (!loci || !StructureElement.Loci.is(loci) || loci.structure.root !== this.structure.obj.data.root) return null;
    const location = StructureElement.Loci.getFirstLocation(loci);
    if (!location) return null;
    const chain = StructureProperties.chain.auth_asym_id(location), number = StructureProperties.residue.auth_seq_id(location);
    const icode = StructureProperties.residue.pdbx_PDB_ins_code(location) || "";
    const label = `${chain}:${number}${icode}`;
    const chainData = this.displayChains.find(c => c.id === chain);
    const index = chainData?.residues.findIndex(r => r.label === label);
    const mapping = chain !== this.data.binder_chain && index >= 0
      ? this.data.residue_mapping?.find(r => r.output_chain === chain && Number(r.output_position) === index + 1) : null;
    return {label, chain, number, icode, mapping};
  }
  fit() {
    return this.enqueue(() => {
      this.cameraFocusLabels = null;
      this.viewer.plugin.managers.camera.reset(undefined, 0);
    });
  }
  observeResize(host) {
    if (typeof ResizeObserver === "undefined") return;
    this.resizeObserver = new ResizeObserver(() => {
      if (this.disposed || host.clientWidth === 0 || host.clientHeight === 0) return;
      // Layout changes resize the drawing buffer only. Preserve the user's
      // rotation and zoom; fitting/refocusing requires an explicit action.
      this.viewer.handleResize();
    });
    this.resizeObserver.observe(host);
  }
  dispose() {
    if (!this.disposed) {
      this.disposed = true;
      this.resizeObserver?.disconnect();
      this.languageObserver?.disconnect();
      if (typeof document !== "undefined") document.removeEventListener?.("nanocofold:language", this.languageChanged);
      cancelAnimationFrame(this.resizeFrame);
      this.viewer.dispose();
    }
  }
};
