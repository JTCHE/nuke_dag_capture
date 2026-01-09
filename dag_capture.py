"""
DAG Capture - High-resolution screenshot tool for Nuke's node graph.
Supports Nuke 15 (PySide2/OpenGL) and Nuke 16+ (PySide6/QWidget).
"""
import nuke
from math import ceil
from typing import List

# Qt imports based on Nuke version
IS_NUKE_16 = nuke.NUKE_VERSION_MAJOR >= 16
if IS_NUKE_16:
    from PySide6 import QtWidgets, QtGui, QtCore
    ALIGN_RIGHT = QtCore.Qt.AlignmentFlag.AlignRight
    STYLED_PANEL = QtWidgets.QFrame.Shape.StyledPanel
    BUTTONS = QtWidgets.QDialogButtonBox.StandardButton.Ok | QtWidgets.QDialogButtonBox.StandardButton.Cancel
    COMP_MODE = QtGui.QPainter.CompositionMode.CompositionMode_SourceOver
else:
    from PySide2 import QtWidgets, QtOpenGL, QtGui, QtCore
    ALIGN_RIGHT = QtCore.Qt.AlignRight
    STYLED_PANEL = QtWidgets.QFrame.StyledPanel
    BUTTONS = QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel
    COMP_MODE = QtGui.QPainter.CompositionMode_SourceOver


class DagInfo:
    """DAG widget and associated group node."""
    def __init__(self, widget, group, name):
        self.widget, self.group, self.name = widget, group, name


def find_dags() -> List[DagInfo]:
    """Find all available DAG widgets."""
    dags = {}
    for w in QtWidgets.QApplication.allWidgets():
        name = w.objectName()
        if not name or not name.startswith('DAG.') or name in dags:
            continue
        suffix = name[4:]
        child = next((c for c in w.children() if c.objectName() == 'DAG'), None)
        if child:
            dags[name] = DagInfo(child, None, f"Root (Panel {suffix})")
        elif IS_NUKE_16 and not suffix.isdigit():
            group = nuke.toNode(suffix)
            dags[name] = DagInfo(w, group, f"{suffix} ({group.Class()})" if group else suffix)
    return sorted(dags.values(), key=lambda d: (0 if not d.group else 1, d.name))


def grab_dag(dag, painter, x, y):
    """Capture DAG widget to painter."""
    try:
        dag.updateGL()
        img = dag.grabFrameBuffer()
    except AttributeError:
        QtWidgets.QApplication.processEvents()
        screen = QtWidgets.QApplication.primaryScreen()
        pos = dag.mapToGlobal(QtCore.QPoint(0, 0))
        img = screen.grabWindow(0, pos.x(), pos.y(), dag.width(), dag.height()).toImage()
    painter.drawImage(x, y, img)


def zoom_dag(group, zoom, center):
    """Zoom DAG using proper group context."""
    if group:
        with group:
            nuke.zoom(zoom, center)
    else:
        nuke.zoom(zoom, center)


class DagCaptureWorker(QtCore.QObject):
    """Timer-based capture for Nuke 16+."""
    finished = QtCore.Signal(bool)
    
    def __init__(self, dag_info):
        super().__init__()
        self.dag, self.group = dag_info.widget, dag_info.group
        self.tiles, self.idx = [], 0
        self.pixmap, self.painter, self.orig, self.cfg = None, None, None, {}
        self.timer = QtCore.QTimer()
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._capture)

    def start(self, path, bbox, zoom, margins, crop, delay):
        self.cfg = {'path': path, 'zoom': zoom, 'delay': delay}
        self.orig = (nuke.zoom(), tuple(nuke.center())) if not self.group else None
        if self.group:
            with self.group:
                self.orig = (nuke.zoom(), tuple(nuke.center()))
        
        m = int(margins / zoom)
        min_x, min_y, max_x, max_y = bbox[0]-m, bbox[1]-m, bbox[2]+m, bbox[3]+m
        cap_w, cap_h = self.dag.width() - crop, self.dag.height()
        img_w, img_h = int((max_x-min_x)*zoom), int((max_y-min_y)*zoom)
        
        self.tiles = [(cap_w*tx, cap_h*ty,
                       min_x + cap_w/zoom*tx + (cap_w+crop)/zoom/2,
                       min_y + cap_h/zoom*ty + cap_h/zoom/2)
                      for tx in range(ceil(img_w/cap_w)) for ty in range(ceil(img_h/cap_h))]
        
        self.pixmap = QtGui.QPixmap(img_w, img_h)
        self.painter = QtGui.QPainter(self.pixmap)
        self.painter.setCompositionMode(COMP_MODE)
        self.idx = 0
        QtCore.QTimer.singleShot(150, self._next)  # Initial delay for window animation

    def _next(self):
        if self.idx >= len(self.tiles):
            self._finish()
            return
        _, _, cx, cy = self.tiles[self.idx]
        zoom_dag(self.group, self.cfg['zoom'], (cx, cy))
        self.dag.update()
        QtWidgets.QApplication.processEvents()
        self.timer.start(self.cfg['delay'])

    def _capture(self):
        try: nuke.updateUI()
        except: pass
        for _ in range(10): QtWidgets.QApplication.processEvents()
        grab_dag(self.dag, self.painter, self.tiles[self.idx][0], self.tiles[self.idx][1])
        self.idx += 1
        QtCore.QTimer.singleShot(50, self._next)

    def _finish(self):
        self.painter.end()
        zoom_dag(self.group, self.orig[0], self.orig[1])
        ok = self.pixmap.save(self.cfg['path'])
        self.pixmap, self.painter = None, None
        self.finished.emit(ok)


class DagCaptureThread(QtCore.QThread):
    """Thread-based capture for Nuke 15."""
    def __init__(self, dag_info):
        super().__init__()
        self.dag, self.group = dag_info.widget, dag_info.group
        self.cfg, self.successful = {}, False

    def configure(self, path, bbox, zoom, margins, crop, delay):
        self.cfg = {'path': path, 'bbox': bbox, 'zoom': zoom, 
                    'margins': margins, 'crop': crop, 'delay': delay}

    def run(self):
        import time
        c = self.cfg
        if self.group:
            with self.group: orig = (nuke.zoom(), tuple(nuke.center()))
        else: orig = (nuke.zoom(), tuple(nuke.center()))
        
        m = int(c['margins']/c['zoom'])
        min_x, min_y, max_x, max_y = c['bbox'][0]-m, c['bbox'][1]-m, c['bbox'][2]+m, c['bbox'][3]+m
        cap_w, cap_h = self.dag.width()-c['crop'], self.dag.height()
        img_w, img_h = int((max_x-min_x)*c['zoom']), int((max_y-min_y)*c['zoom'])
        
        pix = QtGui.QPixmap(img_w, img_h)
        p = QtGui.QPainter(pix)
        p.setCompositionMode(COMP_MODE)
        
        for tx in range(ceil(img_w/cap_w)):
            cx = min_x + cap_w/c['zoom']*tx + (cap_w+c['crop'])/c['zoom']/2
            for ty in range(ceil(img_h/cap_h)):
                cy = min_y + cap_h/c['zoom']*ty + cap_h/c['zoom']/2
                nuke.executeInMainThreadWithResult(zoom_dag, (self.group, c['zoom'], (cx, cy)))
                time.sleep(c['delay'])
                nuke.executeInMainThreadWithResult(grab_dag, (self.dag, p, cap_w*tx, cap_h*ty))
        
        p.end()
        nuke.executeInMainThreadWithResult(zoom_dag, (self.group, orig[0], orig[1]))
        self.successful = pix.save(c['path'])


class DagCapturePanel(QtWidgets.QDialog):
    """DAG capture settings dialog."""
    
    def __init__(self):
        super().__init__(QtWidgets.QApplication.activeWindow())
        self.dags = find_dags()
        if not self.dags:
            raise RuntimeError("No DAG panels found. Open a DAG view first.")
        self.dag, self.worker, self.sel = None, None, []
        self._build_ui()
        self.dag_cb.setCurrentIndex(next((i for i,d in enumerate(self.dags) if d.group), 0))

    def _build_ui(self):
        self.setWindowTitle("DAG Capture")
        self.setMinimumWidth(320)
        L = QtWidgets.QFormLayout(self)
        L.setLabelAlignment(ALIGN_RIGHT)
        L.setFieldGrowthPolicy(QtWidgets.QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow if IS_NUKE_16 else QtWidgets.QFormLayout.AllNonFixedFieldsGrow)
        
        # DAG selector
        row = QtWidgets.QHBoxLayout()
        self.dag_cb = QtWidgets.QComboBox()
        self.dag_cb.addItems([d.name for d in self.dags])
        self.dag_cb.currentIndexChanged.connect(self._dag_changed)
        row.addWidget(self.dag_cb, 1)
        btn = QtWidgets.QPushButton("↻")
        btn.setFixedWidth(30)
        btn.clicked.connect(self._refresh)
        row.addWidget(btn)
        L.addRow("DAG:", row)
        
        # Path
        row = QtWidgets.QHBoxLayout()
        self.path = QtWidgets.QLineEdit()
        row.addWidget(self.path)
        btn = QtWidgets.QPushButton("...")
        btn.setFixedWidth(30)
        btn.clicked.connect(lambda: self.path.setText(
            QtWidgets.QFileDialog.getSaveFileName(self, "Save", "", "PNG (*.png)")[0] or self.path.text()))
        row.addWidget(btn)
        L.addRow("File:", row)
        
        # Settings
        self.zoom = QtWidgets.QDoubleSpinBox()
        self.zoom.setRange(0.01, 5); self.zoom.setValue(1); self.zoom.setSingleStep(0.25)
        self.zoom.valueChanged.connect(self._update)
        L.addRow("Zoom:", self.zoom)
        
        self.margins = QtWidgets.QSpinBox()
        self.margins.setRange(0, 500); self.margins.setValue(20); self.margins.setSuffix(" px")
        self.margins.valueChanged.connect(self._update)
        L.addRow("Margins:", self.margins)
        
        self.crop = QtWidgets.QSpinBox()
        self.crop.setRange(0, 500); self.crop.setValue(200); self.crop.setSuffix(" px")
        self.crop.setToolTip("Crop minimap from right")
        self.crop.valueChanged.connect(self._update)
        L.addRow("Crop Right:", self.crop)
        
        self.delay = QtWidgets.QDoubleSpinBox()
        self.delay.setRange(0, 2); self.delay.setValue(0.10 if IS_NUKE_16 else 0)
        self.delay.setSuffix(" s"); self.delay.setSingleStep(0.05)
        self.delay.valueChanged.connect(self._update)
        L.addRow("Tile Delay:", self.delay)
        
        self.nodes = QtWidgets.QComboBox()
        self.nodes.addItems(["All Nodes", "Selected"])
        self.nodes.currentIndexChanged.connect(self._update)
        L.addRow("Capture:", self.nodes)
        
        self.desel = QtWidgets.QCheckBox("Deselect nodes before capture")
        self.desel.setChecked(True)
        L.addRow("", self.desel)
        
        self.info = QtWidgets.QLabel()
        f = QtWidgets.QFrame(); f.setFrameStyle(STYLED_PANEL)
        QtWidgets.QVBoxLayout(f).addWidget(self.info)
        L.addRow(f)
        
        btns = QtWidgets.QDialogButtonBox(BUTTONS)
        btns.accepted.connect(self._capture)
        btns.rejected.connect(self.reject)
        L.addRow(btns)
        
        self._dag_changed(self.dag_cb.currentIndex())

    def _dag_changed(self, i):
        if 0 <= i < len(self.dags):
            self.dag = self.dags[i]
            self.setWindowTitle(f"DAG Capture - {self.dag.name}")
            self._update()

    def _refresh(self):
        cur = self.dag_cb.currentText()
        self.dags = find_dags()
        self.dag_cb.blockSignals(True)
        self.dag_cb.clear()
        self.dag_cb.addItems([d.name for d in self.dags])
        self.dag_cb.setCurrentIndex(next((i for i,d in enumerate(self.dags) if d.name==cur), 0))
        self.dag_cb.blockSignals(False)
        self._dag_changed(self.dag_cb.currentIndex())

    def _bbox(self):
        g = self.dag.group
        if g:
            with g: nodes = nuke.allNodes() if self.nodes.currentIndex()==0 else nuke.selectedNodes()
        else: nodes = nuke.allNodes() if self.nodes.currentIndex()==0 else nuke.selectedNodes()
        if not nodes: return (0,0,100,100)
        return (min(n.xpos() for n in nodes), min(n.ypos() for n in nodes),
                max(n.xpos()+n.screenWidth() for n in nodes), max(n.ypos()+n.screenHeight() for n in nodes))

    def _update(self):
        if not self.dag: return
        b = self._bbox()
        z, m, cr = self.zoom.value(), self.margins.value(), self.crop.value()
        cw, ch = self.dag.widget.width()-cr, self.dag.widget.height()
        if cw <= 0: self.info.setText("Error: Crop > DAG width"); return
        iw, ih = int((b[2]-b[0])*z + m*2), int((b[3]-b[1])*z + m*2)
        tiles = ceil(iw/cw) * ceil(ih/ch)
        self.info.setText(f"Output: {iw} × {ih} px\nTiles: {tiles}\nEstimated Capture Duration: ~{tiles*self.delay.value():.1f}s")

    def _capture(self):
        if not self.path.text(): nuke.message("Specify output path."); return
        self.hide()
        b = self._bbox()
        if self.desel.isChecked():
            if self.dag.group:
                with self.dag.group: self.sel = nuke.selectedNodes()
            else: self.sel = nuke.selectedNodes()
            for n in self.sel: n.setSelected(False)
        
        if IS_NUKE_16:
            self.worker = DagCaptureWorker(self.dag)
            self.worker.finished.connect(self._done)
            self.worker.start(self.path.text(), b, self.zoom.value(), 
                              self.margins.value(), self.crop.value(), int(self.delay.value()*1000))
        else:
            self.worker = DagCaptureThread(self.dag)
            self.worker.finished.connect(lambda: self._done(self.worker.successful))
            self.worker.configure(self.path.text(), b, self.zoom.value(),
                                  self.margins.value(), self.crop.value(), self.delay.value())
            self.worker.start()

    def _done(self, ok):
        for n in self.sel: n.setSelected(True)
        self.sel = []
        nuke.message(f"Saved: {self.path.text()}" if ok else "Capture failed.")


def open_dag_capture():
    DagCapturePanel().show()

if __name__ == '__main__':
    open_dag_capture()