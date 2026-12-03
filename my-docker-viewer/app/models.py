from dataclasses import dataclass, field
from typing import List, Optional


@dataclass
class Container:
    """A single row from `docker ps -a`, merged with its live `docker
    stats` sample when the container is running (cpu/mem fields are None
    for stopped containers, since docker stats only reports on running
    ones)."""

    id: str
    names: str
    image: str
    command: str
    created_at: str
    status: str
    state: str
    size: str = ""
    ports: str = ""
    # Docker's own "N units ago" rendering of created_at (its `RunningFor`
    # field, despite the name it's relative to creation, not last start) -
    # used for display; created_at is kept as docker's raw, lexicographically
    # sortable timestamp string for column sorting.
    created_for: str = ""
    # Comma-separated network names, read straight off `docker ps`'s own
    # `Networks` field - the same free field NetworkRepository already uses
    # to cross-reference containers, no extra `docker inspect` call needed.
    networks: str = ""
    cpu_percent: Optional[str] = None
    mem_usage: Optional[str] = None
    mem_percent: Optional[str] = None

    @property
    def is_running(self) -> bool:
        return self.state.lower() in ("running", "restarting")


@dataclass
class ImageNode:
    """One local image as a node of the Images Tree screen's parent/child
    hierarchy (`ImageRepository.lineage()`). Docker no longer reports an
    image's parent at all (`.Parent` is gone from `docker image inspect` as
    of Docker 29, and was empty for pulled/BuildKit images long before
    that), so `parent_id` is *inferred*: image B is a child of image A when
    A's ordered `RootFS.Layers` list is a strict prefix of B's - i.e. B was built
    `FROM` A (or FROM something built FROM A that isn't present locally).
    `parent_id` is the closest such image, `None` for a root.

    One node per distinct image ID, not per tag - an image with several
    tags (`python:3.12-slim` and `python:3.12.8-slim`, say) is the same
    node, every tag listed in `repo_tags`."""

    id: str  # short (12-char) ID, same form `docker image ls` reports
    full_id: str
    repo_tags: List[str]
    created: str  # docker's raw RFC 3339 timestamp, lexicographically sortable
    size_bytes: int
    layers: List[str]
    containers: int = 0
    parent_id: Optional[str] = None
    # Filled in by link_image_parents() once parents are linked.
    children: List["ImageNode"] = field(default_factory=list)
    # Labels of other images with this exact layer list - never linked as
    # parent/child, see link_image_parents for why.
    same_layers_as: List[str] = field(default_factory=list)

    @property
    def is_dangling(self) -> bool:
        return not self.repo_tags

    @property
    def label(self) -> str:
        if self.is_dangling:
            return f"<none> ({self.id})"
        return self.repo_tags[0]

    @property
    def reference(self) -> str:
        """Same meaning as `Image.reference` - what to hand
        `show_image_details`/`docker image rm`."""
        return self.id if self.is_dangling else self.repo_tags[0]

    @property
    def layer_count(self) -> int:
        return len(self.layers)

    def descendant_count(self) -> int:
        return sum(1 + child.descendant_count() for child in self.children)


@dataclass
class Image:
    """A single row from `docker image ls` (no `-a` - that flag also lists
    intermediate build-cache layers, which aren't things a user would ever
    remove/prune individually; the plain, no-`-a` list is what `docker
    images` and every other docker tool shows by default). `containers` is
    docker's own count of containers - running or stopped - currently
    referencing this image, read straight off the `Containers` format
    placeholder; no cross-referencing against `docker ps` needed to get it."""

    id: str
    repository: str
    tag: str
    created_at: str
    created_since: str
    size: str = ""
    containers: int = 0

    @property
    def is_dangling(self) -> bool:
        return self.repository == "<none>" or self.tag == "<none>"

    @property
    def reference(self) -> str:
        """What to pass to `docker image rm`, and this row's stable
        identity for re-selecting it after a reload - the ID for a
        dangling image (no meaningful repo:tag to give docker), otherwise
        `repository:tag`."""
        if self.is_dangling:
            return self.id
        return f"{self.repository}:{self.tag}"

    @property
    def status(self) -> str:
        """Client-side classification, not something docker reports
        directly - drives both the Status column and the status filter."""
        if self.is_dangling:
            return "Dangling"
        return "In use" if self.containers > 0 else "Unused"


@dataclass
class DependentContainer:
    """One container built from an image being considered for removal -
    found via `ImageRepository.find_dependents`. Regardless of state
    (running or stopped): a cascading image removal takes out every
    container that used it, not just the running ones."""

    id: str
    names: str
    state: str


@dataclass
class DependentResource:
    """A volume or network name discovered in use by an image's dependent
    containers. `shared` is True when some OTHER container - outside the
    set that would be removed - still uses it too, in which case a cascade
    removal skips it rather than breaking that other container; mirrors
    `Mount.shared`'s reasoning in spirit, but checked directly against
    docker (`docker ps --filter volume=.../network=...`) rather than
    inferred from a mounts list, since networks aren't mounts at all."""

    name: str
    shared: bool = False


@dataclass
class ImageDependents:
    """Everything `ImageRepository.remove_with_dependents` would take out
    alongside the image itself - the result of a read-only lookup
    (`find_dependents`), shown to the user before they commit to it."""

    containers: List[DependentContainer] = field(default_factory=list)
    volumes: List[DependentResource] = field(default_factory=list)
    networks: List[DependentResource] = field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        return not self.containers and not self.volumes and not self.networks


@dataclass
class Volume:
    """A single row from `docker volume ls`. `containers`/`container_names`
    count distinct containers (running or stopped) that mount this volume -
    computed client-side (`VolumeRepository.list()`) from every container's
    own mounts, since `docker volume ls` itself doesn't report usage.
    `image_names` is the deduplicated set of images those containers were
    run from - read straight off the same `docker ps` rows `container_names`
    already comes from (its own `Image` field), no extra docker call.
    Both exist to answer "what is this volume actually for" - container/
    image references are what falls back to a short ID when nothing more
    readable is available, same as docker itself reports for an unnamed
    container or an untagged image.

    `size_bytes` is `None` until computed - `docker volume ls` always
    reports size as `"N/A"` (real numbers need `docker system df -v`, which
    is text-only and doesn't break sizes out per volume anyway), so
    `VolumesPage`'s Calculate button sizes it the same way
    `DiskUsageRepository` sizes a container's volume mounts: a disposable
    helper container running `du` against it. Comparably expensive to that
    screen's Calculate (one throwaway container per volume), so it's
    opt-in here too rather than run automatically on every load.
    `size_error` carries why sizing failed for one volume (removed
    mid-calculation, permission issue, ...) without blocking the rest."""

    name: str
    driver: str
    mountpoint: str
    scope: str
    containers: int = 0
    container_names: List[str] = field(default_factory=list)
    image_names: List[str] = field(default_factory=list)
    size_bytes: Optional[int] = None
    size_error: Optional[str] = None

    @property
    def is_in_use(self) -> bool:
        return self.containers > 0

    @property
    def status(self) -> str:
        return "In use" if self.is_in_use else "Unused"


@dataclass
class Network:
    """A single row from `docker network ls`. `containers`/`container_names`
    count distinct containers (running or stopped) attached to it - read
    straight off each container's own `docker ps` `Networks` field
    (`NetworkRepository.list()`), no extra `docker inspect` calls needed."""

    id: str
    name: str
    driver: str
    scope: str
    containers: int = 0
    container_names: List[str] = field(default_factory=list)

    @property
    def is_builtin(self) -> bool:
        """docker creates these itself at daemon startup and never lets you
        remove them - Remove is disabled outright for these rather than
        left to fail against docker's own refusal."""
        return self.name in ("bridge", "host", "none")

    @property
    def is_in_use(self) -> bool:
        return self.containers > 0

    @property
    def status(self) -> str:
        return "In use" if self.is_in_use else "Unused"


@dataclass
class Mount:
    """One entry from a container's `docker inspect` Mounts array. `kind` is
    docker's own mount `Type` ("volume", "bind", "tmpfs", ...). `identifier`
    is what you'd pass to `docker run -v <identifier>:...` to reach the same
    data - the volume name for a "volume" mount, the host path (`Source`)
    for a "bind" mount; unused (empty) for kinds we don't size (e.g. tmpfs,
    which is memory-backed and has no disk footprint to measure).
    `shared` is True when some *other* container also mounts this same
    volume/path - freeing it isn't as simple as removing just this one
    container, which matters for a "what can I delete to reclaim space"
    view."""

    kind: str
    identifier: str
    destination: str
    shared: bool = False


@dataclass
class ContainerDiskUsage:
    """Disk usage for one container, computed on demand (see
    `DiskUsageRepository`) rather than loaded eagerly like `Container` -
    identity/mounts are cheap and known up front, but sizing them means
    running `du`, which is comparatively slow. `layer_bytes` and
    `mounts_bytes` are None until computed; `notes` collects
    human-readable caveats (a mount that's shared, unsupported, or could
    no longer be found) without blocking the rest of the total."""

    id: str
    names: str
    image: str
    mounts: List[Mount] = field(default_factory=list)
    layer_bytes: Optional[int] = None
    mounts_bytes: Optional[int] = None
    notes: List[str] = field(default_factory=list)
    error: Optional[str] = None

    @property
    def is_ready(self) -> bool:
        return self.error is not None or (self.layer_bytes is not None and self.mounts_bytes is not None)

    @property
    def total_bytes(self) -> Optional[int]:
        if self.layer_bytes is None or self.mounts_bytes is None:
            return None
        return self.layer_bytes + self.mounts_bytes
