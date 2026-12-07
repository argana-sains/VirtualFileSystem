import os
import json
import math
import shutil
import struct
import subprocess
from datetime import datetime
import tkinter as tk
from tkinter import messagebox, ttk, filedialog, simpledialog

# Konfigurasi sistem
DISK_NAME = "disk"
DEFAULT_HOST_DIR = os.path.abspath("vfs_sync")
HEADER_SIZE = 131072
DEFAULT_BLOCK_SIZE = 4096
MAX_INODES = 256
PREFIX_SIZE = 16
MAGIC = b"PYVFS001"

# Warna VFS
COLOR_BG_MAIN = "#1e1e2f"
COLOR_CARD = "#2d2d44"
COLOR_TEXT = "#ffffff"
COLOR_BTN_PRIMARY = "#4e73df"
COLOR_BTN_SUCCESS = "#1cc88a"
COLOR_BTN_WARNING = "#f6c23e"
COLOR_BTN_DANGER = "#e74a3b"


class VFSError(Exception):
    pass


class VirtualFileSystem:
    def __init__(self, disk_path=DISK_NAME, host_root=DEFAULT_HOST_DIR):
        self.disk_path = disk_path
        self.host_root = host_root
        self.meta = None
        os.makedirs(self.host_root, exist_ok=True)

    def exists(self):
        return os.path.isfile(self.disk_path)

    def _load(self):
        if not self.exists():
            raise VFSError("Disk tidak tersedia. Silakan buat format disk terlebih dahulu.")
        with open(self.disk_path, "rb") as f:
            prefix = f.read(PREFIX_SIZE)
            if len(prefix) < PREFIX_SIZE or prefix[:8] != MAGIC:
                raise VFSError("Format disk rusak.")
            meta_len = struct.unpack(">I", prefix[8:12])[0]
            raw = f.read(meta_len)
            self.meta = json.loads(raw.decode("utf-8"))
        return self.meta

    def _save_meta(self):
        raw = json.dumps(self.meta, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        if len(raw) > HEADER_SIZE - PREFIX_SIZE:
            raise VFSError("Metadata terlalu besar!")
        with open(self.disk_path, "r+b") as f:
            f.seek(0)
            f.write(MAGIC + struct.pack(">I", len(raw)) + b"\x00" * 4)
            f.write(raw)
            f.write(b"\x00" * (HEADER_SIZE - PREFIX_SIZE - len(raw)))

    def _require(self):
        if self.meta is None:
            self._load()

    def _get_host_path(self, inode_id):
        """Menyusun path asli di Windows File Explorer berdasarkan rantai parent inode."""
        parts = []
        curr_id = inode_id
        while curr_id is not None and curr_id != 0:
            ino = self.meta["inodes"].get(str(curr_id))
            if not ino:
                break
            parts.append(ino["name"])
            curr_id = ino["parent"]
        parts.reverse()
        return os.path.join(self.host_root, *parts) if parts else self.host_root

    def _sync_all_to_host(self):
        """Menyelaraskan isi VFS ke folder fisik tanpa menghapus file asli yang sudah ada."""
        self._require()
        os.makedirs(self.host_root, exist_ok=True)

        sorted_inodes = sorted(self.meta["inodes"].values(), key=lambda x: x["id"])
        for ino in sorted_inodes:
            if ino["id"] == 0:
                continue
            target_path = self._get_host_path(ino["id"])
            if ino["type"] == "dir":
                os.makedirs(target_path, exist_ok=True)

        for ino in sorted_inodes:
            if ino["type"] == "file":
                target_path = self._get_host_path(ino["id"])
                os.makedirs(os.path.dirname(target_path), exist_ok=True)
                content = "" if ino["size"] == 0 else self.read_file(ino["name"], ino["parent"])
                with open(target_path, "w", encoding="utf-8") as f:
                    f.write(content)

    def format_disk(self, size_mb=10):
        total_size = size_mb * 1024 * 1024
        total_blocks = (total_size - HEADER_SIZE) // DEFAULT_BLOCK_SIZE

        self.meta = {
            "version": 1,
            "disk_name": self.disk_path,
            "disk_size": total_size,
            "block_size": DEFAULT_BLOCK_SIZE,
            "total_blocks": total_blocks,
            "free_blocks": list(range(total_blocks)),
            "next_inode": 1,
            "inodes": {
                "0": {
                    "id": 0, "name": "/", "type": "dir", "parent": None,
                    "size": 0, "blocks": [], "created_at": str(datetime.now().strftime("%Y-%m-%d %H:%M"))
                }
            }
        }
        with open(self.disk_path, "wb") as f:
            f.truncate(total_size)
        self._save_meta()
        self._sync_all_to_host()

    def list_dir(self, current_dir_id):
        self._require()
        result = []
        for inode in self.meta["inodes"].values():
            if inode["parent"] == current_dir_id:
                result.append(inode)
        return sorted(result, key=lambda x: (x["type"] != "dir", x["name"].lower()))

    def buat_direktori(self, name, parent_id):
        self._require()
        name = name.strip("/")
        if not name:
            raise VFSError("Nama folder harus di isi.")

        if len(self.meta["inodes"]) >= MAX_INODES:
            raise VFSError("Batas maksimum inode tercapai.")

        for ino in self.meta["inodes"].values():
            if ino["name"] == name and ino["parent"] == parent_id:
                raise VFSError(f"Folder '{name}' sudah ada di direktori ini.")

        inode_id = self.meta["next_inode"]
        self.meta["next_inode"] += 1
        self.meta["inodes"][str(inode_id)] = {
            "id": inode_id, "name": name, "type": "dir", "parent": parent_id,
            "size": 0, "blocks": [], "created_at": str(datetime.now().strftime("%Y-%m-%d %H:%M"))
        }
        self._save_meta()
        os.makedirs(self._get_host_path(inode_id), exist_ok=True)

    def create_and_write(self, name, content, parent_id):
        self._require()
        name = name.strip("/")
        if not name:
            raise VFSError("Nama file tidak boleh kosong.")

        if len(self.meta["inodes"]) >= MAX_INODES:
            raise VFSError("Batas maksimum inode tercapai.")

        for ino in self.meta["inodes"].values():
            if ino["name"] == name and ino["parent"] == parent_id:
                raise VFSError(f"Nama '{name}' sudah digunakan di direktori ini.")

        if content is None:
            content = ""
        if isinstance(content, (list, tuple)):
            content = "".join(map(str, content))

        data = str(content).encode("utf-8")
        size = len(data)

        needed = math.ceil(size / DEFAULT_BLOCK_SIZE) if size > 0 else 1
        if needed > len(self.meta["free_blocks"]):
            raise VFSError("Ruang disk tidak cukup")

        blocks = self.meta["free_blocks"][:needed]
        self.meta["free_blocks"] = self.meta["free_blocks"][needed:]

        inode_id = self.meta["next_inode"]
        self.meta["next_inode"] += 1

        self.meta["inodes"][str(inode_id)] = {
            "id": inode_id, "name": name, "type": "file", "parent": parent_id,
            "size": size, "blocks": blocks, "created_at": str(datetime.now().strftime("%Y-%m-%d %H:%M"))
        }

        if size > 0 and blocks:
            with open(self.disk_path, "r+b") as f:
                for i, b_no in enumerate(blocks):
                    f.seek(HEADER_SIZE + b_no * DEFAULT_BLOCK_SIZE)
                    chunk = data[i * DEFAULT_BLOCK_SIZE : (i + 1) * DEFAULT_BLOCK_SIZE]
                    f.write(chunk)

        self._save_meta()

        host_file_path = self._get_host_path(inode_id)
        os.makedirs(os.path.dirname(host_file_path), exist_ok=True)
        with open(host_file_path, "wb") as hf:
            hf.write(data)

    def read_file(self, name, current_dir_id):
        self._require()
        target = None
        for ino in self.meta["inodes"].values():
            if ino["name"] == name and ino["parent"] == current_dir_id and ino["type"] == "file":
                target = ino
                break
        if not target:
            raise VFSError(f"File '{name}' tidak ditemukan.")

        if target["size"] == 0 or not target["blocks"]:
            return "(File ini kosong)"

        data_bytes = bytearray()
        with open(self.disk_path, "rb") as f:
            for b_no in target["blocks"]:
                f.seek(HEADER_SIZE + b_no * DEFAULT_BLOCK_SIZE)
                data_bytes.extend(f.read(DEFAULT_BLOCK_SIZE))

        actual_data = bytes(data_bytes[:target["size"]])

        try:
            return actual_data.decode("utf-8")
        except UnicodeDecodeError:
            return actual_data.decode("latin-1", errors="replace")

    def copy_file(self, src_name, dest_name, current_dir_id):
        self._require()
        src = None
        for ino in self.meta["inodes"].values():
            if ino["name"] == src_name and ino["parent"] == current_dir_id:
                src = ino
                break
        if not src or src["type"] == "dir":
            raise VFSError("File tidak ditemukan atau merupakan folder.")

        content = "" if src["size"] == 0 else self.read_file(src_name, current_dir_id)
        self.create_and_write(dest_name, content, current_dir_id)

    def move_file(self, name, current_dir_id, target_parent_id):
        self._require()
        target = None
        for ino_id, ino in self.meta["inodes"].items():
            if ino["name"] == name and ino["parent"] == current_dir_id:
                target = ino
                break

        if not target:
            raise VFSError(f"File '{name}' tidak ditemukan di direktori ini.")

        for ino in self.meta["inodes"].values():
            if ino["parent"] == target_parent_id and ino["name"] == name:
                raise VFSError(f"Item dengan nama '{name}' sudah ada di direktori tujuan")

        old_host_path = self._get_host_path(target["id"])
        target["parent"] = target_parent_id
        new_host_path = self._get_host_path(target["id"])

        self._save_meta()
        if os.path.exists(old_host_path):
            os.makedirs(os.path.dirname(new_host_path), exist_ok=True)
            shutil.move(old_host_path, new_host_path)

    def delete_item(self, name, current_dir_id):
        self._require()
        target_id = None
        target_inode = None
        for ino_id, ino in self.meta["inodes"].items():
            if ino["name"] == name and ino["parent"] == current_dir_id:
                target_id = ino_id
                target_inode = ino
                break
        if not target_inode:
            raise VFSError("Item tidak ditemukan.")

        if target_inode["type"] == "dir":
            for ino in self.meta["inodes"].values():
                if ino["parent"] == target_inode["id"]:
                    raise VFSError("Folder tidak kosong, hapus isi folder terlebih dahulu.")

        host_path = self._get_host_path(target_inode["id"])

        if target_inode["type"] == "file":
            self.meta["free_blocks"].extend(target_inode["blocks"])
            self.meta["free_blocks"].sort()

        del self.meta["inodes"][target_id]
        self._save_meta()

        if os.path.isdir(host_path):
            os.rmdir(host_path)
        elif os.path.isfile(host_path):
            os.remove(host_path)

    def get_statistik(self):
        self._require()
        total_size = self.meta["disk_size"]
        block_size = self.meta["block_size"]
        total_blocks = self.meta["total_blocks"]
        free_blocks_count = len(self.meta["free_blocks"])
        used_blocks_count = total_blocks - free_blocks_count
        used_inodes = len(self.meta["inodes"]) - 1

        return {
            "total_size": total_size,
            "block_size": block_size,
            "total_blocks": total_blocks,
            "used_blocks": used_blocks_count,
            "free_blocks": free_blocks_count,
            "used_inodes": used_inodes,
            "max_inodes": MAX_INODES,
            "used_bytes": used_blocks_count * block_size,
            "free_bytes": free_blocks_count * block_size
        }


# Jendela pop up untuk create file
class LargeCreateFileDialog(tk.Toplevel):
    def __init__(self, parent, current_path):
        super().__init__(parent)
        self.title("Buat & Tulis File Baru")
        self.geometry("460x360")
        self.configure(bg=COLOR_BG_MAIN)
        self.resizable(False, False)

        self.file_name = None
        self.file_content = None

        self.transient(parent)
        self.grab_set()

        tk.Label(self, text=f"Lokasi Path VFS: {current_path}", font=("Arial", 10, "bold"), bg=COLOR_BG_MAIN, fg="#f6c23e").pack(pady=12)

        tk.Label(self, text="Nama File (contoh: tugas.txt):", font=("Arial", 9, "bold"), bg=COLOR_BG_MAIN, fg=COLOR_TEXT).pack(anchor="w", padx=25)
        self.name_entry = tk.Entry(self, font=("Arial", 11), width=40)
        self.name_entry.pack(pady=5, padx=25)
        self.name_entry.focus()

        tk.Label(self, text="Isi Konten File:", font=("Arial", 9, "bold"), bg=COLOR_BG_MAIN, fg=COLOR_TEXT).pack(anchor="w", padx=25, pady=(5, 0))

        self.content_text = tk.Text(self, font=("Arial", 10), width=40, height=8, wrap=tk.WORD)
        self.content_text.pack(pady=5, padx=25, fill=tk.BOTH, expand=True)

        btn_frame = tk.Frame(self, bg=COLOR_BG_MAIN)
        btn_frame.pack(pady=12)

        tk.Button(btn_frame, text="Simpan", command=self.on_save, bg=COLOR_BTN_SUCCESS, fg=COLOR_TEXT, width=12, relief="flat").pack(side=tk.LEFT, padx=8)
        tk.Button(btn_frame, text="Batal", command=self.destroy, bg=COLOR_BTN_DANGER, fg=COLOR_TEXT, width=12, relief="flat").pack(side=tk.LEFT, padx=8)

    def on_save(self):
        name = self.name_entry.get().strip()
        content = self.content_text.get("1.0", tk.END).strip()
        if not name:
            messagebox.showerror("Error", "Nama file harus di isi", parent=self)
            return
        self.file_name = name
        self.file_content = content
        self.destroy()


class VFSGUI:
    def __init__(self, root):
        self.root = root
        self.root.title("Virtual File System & Windows Explorer Sync")
        self.root.geometry("1280x620")
        self.root.configure(bg=COLOR_BG_MAIN)

        self.vfs = VirtualFileSystem()
        if not self.vfs.exists():
            self.vfs.format_disk(10)
        else:
            self.vfs._sync_all_to_host()

        self.current_dir_id = 0
        self.current_path_str = "/"

        self.setup_ui()
        self.refresh_all()

    def setup_ui(self):
        # 1. Judul Utama di Paling Atas
        title = tk.Label(
            self.root,
            text="📁 VIRTUAL FILE SYSTEM",
            font=("Arial", 14, "bold"),
            bg=COLOR_BG_MAIN,
            fg=COLOR_TEXT
        )
        title.pack(pady=(10, 6))

        # 2. Toolbar Semua Ikon / Tombol Sejajar Satu Baris di Bawah Judul VFS
        toolbar_frame = tk.Frame(self.root, bg=COLOR_BG_MAIN)
        toolbar_frame.pack(fill=tk.X, padx=15, pady=(0, 8))

        # Grup Tombol VFS (kiri toolbar)
        tk.Button(toolbar_frame, text="⚙️ Format", command=self.gui_format, bg=COLOR_BTN_DANGER, fg=COLOR_TEXT, padx=10, pady=4, relief="flat").pack(side=tk.LEFT, padx=2)
        tk.Button(toolbar_frame, text="📁 Buat Folder", command=self.gui_buat_direktori, bg=COLOR_BTN_PRIMARY, fg=COLOR_TEXT, padx=10, pady=4, relief="flat").pack(side=tk.LEFT, padx=2)
        tk.Button(toolbar_frame, text="📄 Create/Write", command=self.gui_create_write, bg=COLOR_BTN_SUCCESS, fg=COLOR_TEXT, padx=10, pady=4, relief="flat").pack(side=tk.LEFT, padx=2)
        tk.Button(toolbar_frame, text="📖 Read", command=self.gui_read, bg=COLOR_BTN_SUCCESS, fg=COLOR_TEXT, padx=10, pady=4, relief="flat").pack(side=tk.LEFT, padx=2)
        tk.Button(toolbar_frame, text="📋 Copy", command=self.gui_copy, bg=COLOR_BTN_WARNING, fg="#000", padx=10, pady=4, relief="flat").pack(side=tk.LEFT, padx=2)
        tk.Button(toolbar_frame, text="🚚 Move", command=self.gui_move, bg=COLOR_BTN_WARNING, fg="#000", padx=10, pady=4, relief="flat").pack(side=tk.LEFT, padx=2)
        tk.Button(toolbar_frame, text="📊 Info/Stat", command=self.gui_info, bg="#36b9cc", fg=COLOR_TEXT, padx=10, pady=4, relief="flat").pack(side=tk.LEFT, padx=2)
        tk.Button(toolbar_frame, text="🗑️ Delete", command=self.gui_delete, bg="#858796", fg=COLOR_TEXT, padx=10, pady=4, relief="flat").pack(side=tk.LEFT, padx=2)

        # Grup Tombol File Explorer PC (kanan toolbar)
        tk.Button(toolbar_frame, text="🔄 Refresh", command=self.refresh_host_explorer, bg="#36b9cc", fg=COLOR_TEXT, padx=10, pady=4, relief="flat").pack(side=tk.RIGHT, padx=2)
        tk.Button(toolbar_frame, text="📁 Ganti Folder PC", command=self.change_host_folder, bg=COLOR_BTN_PRIMARY, fg=COLOR_TEXT, padx=10, pady=4, relief="flat").pack(side=tk.RIGHT, padx=2)
        tk.Button(toolbar_frame, text="📂 Buka Explorer", command=self.open_in_file_explorer, bg=COLOR_BTN_SUCCESS, fg=COLOR_TEXT, padx=10, pady=4, relief="flat").pack(side=tk.RIGHT, padx=2)

        # 3. Container Split 2 Panel (Kiri & Kanan Sejajar Simetris)
        main_split = tk.Frame(self.root, bg=COLOR_BG_MAIN)
        main_split.pack(fill=tk.BOTH, expand=True, padx=15, pady=(0, 12))
        main_split.columnconfigure(0, weight=1, uniform="panel")
        main_split.columnconfigure(1, weight=1, uniform="panel")
        main_split.rowconfigure(0, weight=1)

        # ================= PANEL KIRI: VFS =================
        left_panel = tk.Frame(main_split, bg=COLOR_CARD, padx=10, pady=10)
        left_panel.grid(row=0, column=0, sticky="nsew", padx=(0, 8))

        left_header = tk.Frame(left_panel, bg=COLOR_CARD)
        left_header.pack(fill=tk.X)

        tk.Label(
            left_header,
            text="🖥️ PANEL KIRI: VIRTUAL FILE SYSTEM (VFS)",
            font=("Arial", 11, "bold"),
            bg=COLOR_CARD,
            fg="#f6c23e"
        ).pack(side=tk.LEFT)

        self.btn_back = tk.Button(
            left_header,
            text="⬅ Kembali",
            command=self.go_back,
            bg=COLOR_BTN_PRIMARY,
            fg=COLOR_TEXT,
            font=("Arial", 8, "bold"),
            padx=8,
            pady=1,
            relief="flat"
        )
        self.btn_back.pack(side=tk.RIGHT)
        self.btn_back.pack_forget()

        self.lbl_vfs_path = tk.Label(
            left_panel,
            text=f"Path VFS Aktif: {self.current_path_str}",
            font=("Arial", 9),
            bg=COLOR_CARD,
            fg=COLOR_TEXT,
            anchor="w"
        )
        self.lbl_vfs_path.pack(fill=tk.X, pady=(4, 8))

        tree_left_frame = tk.Frame(left_panel, bg=COLOR_CARD)
        tree_left_frame.pack(fill=tk.BOTH, expand=True)

        cols_left = ("Tipe", "Nama Item", "Ukuran", "Waktu Dibuat")
        self.tree = ttk.Treeview(tree_left_frame, columns=cols_left, show="headings")
        for col in cols_left:
            self.tree.heading(col, text=col)
            self.tree.column(col, width=120, anchor=tk.CENTER)

        self.tree.bind("<Double-1>", self.on_item_double_click)
        scroll_left = ttk.Scrollbar(tree_left_frame, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscroll=scroll_left.set)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scroll_left.pack(side=tk.RIGHT, fill=tk.Y)

        # ================= PANEL KANAN: FILE EXPLORER KOMPUTER =================
        right_panel = tk.Frame(main_split, bg=COLOR_CARD, padx=10, pady=10)
        right_panel.grid(row=0, column=1, sticky="nsew", padx=(8, 0))

        right_header = tk.Frame(right_panel, bg=COLOR_CARD)
        right_header.pack(fill=tk.X)

        tk.Label(
            right_header,
            text="💻 PANEL KANAN: DIREKTORI KOMPUTER (FILE EXPLORER)",
            font=("Arial", 11, "bold"),
            bg=COLOR_CARD,
            fg="#1cc88a"
        ).pack(side=tk.LEFT)

        self.lbl_host_path = tk.Label(
            right_panel,
            text=f"Folder PC: {self.vfs._get_host_path(self.current_dir_id)}",
            font=("Arial", 9),
            bg=COLOR_CARD,
            fg=COLOR_TEXT,
            anchor="w"
        )
        self.lbl_host_path.pack(fill=tk.X, pady=(4, 8))

        tree_right_frame = tk.Frame(right_panel, bg=COLOR_CARD)
        tree_right_frame.pack(fill=tk.BOTH, expand=True)

        cols_right = ("Status PC", "Nama di Explorer", "Ukuran Nyata", "Path Lengkap")
        self.host_tree = ttk.Treeview(tree_right_frame, columns=cols_right, show="headings")
        for col in cols_right:
            self.host_tree.heading(col, text=col)
        self.host_tree.column("Status PC", width=95, anchor=tk.CENTER)
        self.host_tree.column("Nama di Explorer", width=135, anchor=tk.CENTER)
        self.host_tree.column("Ukuran Nyata", width=100, anchor=tk.CENTER)
        self.host_tree.column("Path Lengkap", width=210, anchor=tk.W)

        scroll_right = ttk.Scrollbar(tree_right_frame, orient=tk.VERTICAL, command=self.host_tree.yview)
        self.host_tree.configure(yscroll=scroll_right.set)
        self.host_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scroll_right.pack(side=tk.RIGHT, fill=tk.Y)

    def get_folder_info(self, folder_id):
        count = 0
        total_size = 0
        for inode in self.vfs.meta["inodes"].values():
            if inode["parent"] == folder_id:
                count += 1
                if inode["type"] == "file":
                    total_size += inode["size"]
        return count, total_size

    def refresh_all(self):
        self.refresh_list()
        self.refresh_host_explorer()

    def refresh_list(self):
        for item in self.tree.get_children():
            self.tree.delete(item)
        try:
            self.lbl_vfs_path.config(text=f"Path VFS Aktif: {self.current_path_str}")
            items = self.vfs.list_dir(self.current_dir_id)
            for item in items:
                tipe = "FOLDER" if item["type"] == "dir" else "FILE"
                if item["type"] == "dir":
                    count, total_bytes = self.get_folder_info(item["id"])
                    size = f"{count} item ({total_bytes} byte)"
                else:
                    size = f"{item['size']} byte"
                self.tree.insert("", tk.END, values=(tipe, item["name"], size, item["created_at"]))

            if self.current_dir_id != 0:
                self.btn_back.pack(side=tk.RIGHT)
            else:
                self.btn_back.pack_forget()
        except Exception as e:
            messagebox.showerror("Error", str(e))

    def refresh_host_explorer(self):
        for item in self.host_tree.get_children():
            self.host_tree.delete(item)

        host_dir = self.vfs._get_host_path(self.current_dir_id)
        self.lbl_host_path.config(text=f"Folder PC: {host_dir}")

        if not os.path.exists(host_dir):
            return

        entries = sorted(os.listdir(host_dir), key=lambda x: (not os.path.isdir(os.path.join(host_dir, x)), x.lower()))
        for entry in entries:
            full_path = os.path.join(host_dir, entry)
            if os.path.isdir(full_path):
                status = "📁 FOLDER"
                size_str = f"{len(os.listdir(full_path))} item"
            else:
                status = "📄 FILE"
                size_str = f"{os.path.getsize(full_path)} byte"
            self.host_tree.insert("", tk.END, values=(status, entry, size_str, full_path))

    def open_in_file_explorer(self):
        host_dir = self.vfs._get_host_path(self.current_dir_id)
        os.makedirs(host_dir, exist_ok=True)
        if os.name == "nt":
            os.startfile(host_dir)
        else:
            subprocess.Popen(["xdg-open", host_dir])

    def change_host_folder(self):
        """Memilih folder komputer dan membuat subfolder khusus vfs_sync agar file lama tetap aman."""
        chosen = filedialog.askdirectory(title="Pilih Folder Komputer untuk Sinkronisasi VFS")
        if chosen:
            safe_dir = os.path.join(os.path.abspath(chosen), "vfs_sync")
            os.makedirs(safe_dir, exist_ok=True)
            self.vfs.host_root = safe_dir
            self.vfs._sync_all_to_host()
            self.refresh_host_explorer()
            messagebox.showinfo("Sukses", f"Folder komputer dihubungkan ke:\n{self.vfs.host_root}")

    def on_item_double_click(self, event):
        selected = self.tree.selection()
        if not selected:
            return
        item = self.tree.item(selected)["values"]
        tipe, name = item[0], str(item[1])

        if tipe == "FOLDER":
            for ino in self.vfs.meta["inodes"].values():
                if ino["name"] == name and ino["parent"] == self.current_dir_id and ino["type"] == "dir":
                    self.current_dir_id = ino["id"]
                    if self.current_path_str == "/":
                        self.current_path_str = f"/{name}"
                    else:
                        self.current_path_str = f"{self.current_path_str}/{name}"
                    self.refresh_all()
                    break

    def go_back(self):
        if self.current_dir_id == 0:
            return
        parent_id = 0
        for ino in self.vfs.meta["inodes"].values():
            if ino["id"] == self.current_dir_id:
                parent_id = ino["parent"]
                break

        self.current_dir_id = parent_id
        parts = self.current_path_str.strip("/").split("/")
        if len(parts) > 1:
            self.current_path_str = "/" + "/".join(parts[:-1])
        else:
            self.current_path_str = "/"
        self.refresh_all()

    def gui_format(self):
        if messagebox.askyesno("Konfirmasi Format", "Format ulang akan membuat disk baru serta Superblock. Lanjutkan?"):
            try:
                self.vfs.format_disk(10)
                self.current_dir_id = 0
                self.current_path_str = "/"
                self.refresh_all()
                messagebox.showinfo("Sukses", "Disk baru berhasil dibuat & disinkronkan ke File Explorer!")
            except Exception as e:
                messagebox.showerror("Error", str(e))

    def gui_buat_direktori(self):
        name = simpledialog.askstring("Buat Direktori", "Masukkan nama folder baru:", parent=self.root)
        if name:
            try:
                self.vfs.buat_direktori(name, self.current_dir_id)
                self.refresh_all()
                messagebox.showinfo("Sukses", f"Folder '{name}' berhasil dibuat di VFS dan File Explorer.")
            except Exception as e:
                messagebox.showerror("Error", str(e))

    def gui_create_write(self):
        dialog = LargeCreateFileDialog(self.root, self.current_path_str)
        self.root.wait_window(dialog)

        if dialog.file_name:
            try:
                self.vfs.create_and_write(dialog.file_name, dialog.file_content, self.current_dir_id)
                self.refresh_all()
                messagebox.showinfo("Sukses", f"File '{dialog.file_name}' berhasil dibuat di VFS dan File Explorer!")
            except Exception as e:
                messagebox.showerror("Error", str(e))

    def gui_read(self):
        selected = self.tree.selection()
        if not selected:
            messagebox.showwarning("Peringatan", "Pilih file dari tabel kiri yang ingin dibaca")
            return
        item = self.tree.item(selected)["values"]
        if item[0] == "FOLDER":
            messagebox.showerror("Error", "Item yang dipilih adalah folder.")
            return

        name = str(item[1])
        try:
            content = self.vfs.read_file(name, self.current_dir_id)
            messagebox.showinfo(f"Isi File: {name}", content)
        except Exception as e:
            messagebox.showerror("Error", str(e))

    def gui_copy(self):
        selected = self.tree.selection()
        if not selected:
            messagebox.showwarning("Peringatan", "Pilih file yang ingin di-copy!")
            return
        item = self.tree.item(selected)["values"]
        if item[0] == "FOLDER":
            messagebox.showerror("Error", "Fitur copy hanya untuk file.")
            return

        src_name = str(item[1])
        dest_name = simpledialog.askstring("Copy", f"Nama file salinan baru untuk '{src_name}':", initialvalue=src_name + "_copy", parent=self.root)
        if dest_name:
            try:
                self.vfs.copy_file(src_name, dest_name, self.current_dir_id)
                self.refresh_all()
                messagebox.showinfo("Sukses", f"File berhasil disalin menjadi '{dest_name}'.")
            except Exception as e:
                messagebox.showerror("Error", str(e))

    def gui_move(self):
        selected = self.tree.selection()
        if not selected:
            messagebox.showwarning("Peringatan", "Pilih file/folder yang ingin di-move")
            return
        item = self.tree.item(selected)["values"]
        name = str(item[1])

        folders = {"/ (Root Utama)": 0}
        for ino in self.vfs.meta["inodes"].values():
            if ino["type"] == "dir" and ino["id"] != self.current_dir_id:
                folders[ino["name"]] = ino["id"]

        dest_choice = simpledialog.askstring(
            "Move Item",
            f"Pindahkan '{name}' ke folder tujuan:\n\nPilihan folder:\n- " + "\n- ".join(folders.keys()),
            parent=self.root
        )

        if dest_choice in folders:
            target_parent_id = folders[dest_choice]
            try:
                self.vfs.move_file(name, self.current_dir_id, target_parent_id)
                self.refresh_all()
                messagebox.showinfo("Sukses", f"'{name}' berhasil dipindahkan ke '{dest_choice}'.")
            except Exception as e:
                messagebox.showerror("Error", str(e))
        elif dest_choice is not None:
            messagebox.showerror("Error", "Folder tujuan tidak valid!")

    def gui_info(self):
        try:
            st = self.vfs.get_statistik()
            msg = (
                f"📦 Kapasitas Total Disk : {st['total_size'] / (1024*1024):.2f} MB\n"
                f"🧱 Ukuran Blok         : {st['block_size']} byte\n"
                f"📊 Total Blok Tersedia : {st['total_blocks']}\n"
                f"❌ Blok Terpakai       : {st['used_blocks']}\n"
                f"✅ Sisa Blok Kosong    : {st['free_blocks']}\n"
                f"📂 Inode Terpakai      : {st['used_inodes']} / {st['max_inodes']}\n"
                f"💾 Ruang Data Terpakai : {st['used_bytes']} byte\n"
                f"🗄️ Sisa Ruang Kosong   : {st['free_bytes']} byte\n"
                f"💻 Folder Sinkron PC   : {self.vfs.host_root}"
            )
            messagebox.showinfo("Informasi VFS", msg)
        except Exception as e:
            messagebox.showerror("Error", str(e))

    def gui_delete(self):
        selected = self.tree.selection()
        if not selected:
            messagebox.showwarning("Peringatan", "Pilih file/folder yang ingin dihapus!")
            return
        item = self.tree.item(selected)["values"]
        name = str(item[1])

        if messagebox.askyesno("Konfirmasi Hapus", f"Yakin ingin menghapus '{name}' dari VFS dan File Explorer?"):
            try:
                self.vfs.delete_item(name, self.current_dir_id)
                self.refresh_all()
                messagebox.showinfo("Sukses", f"'{name}' berhasil dihapus.")
            except Exception as e:
                messagebox.showerror("Error", str(e))


if __name__ == "__main__":
    root = tk.Tk()
    app = VFSGUI(root)
    root.mainloop()