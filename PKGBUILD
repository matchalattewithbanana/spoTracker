# Maintainer: spoTracker contributors
pkgname=spotracker-git
pkgver=0.1.r1
pkgrel=1
pkgdesc='Local Spotify listening tracker with Tempo history and LAN sync'
arch=('x86_64')
url='https://github.com/matchalattewithbanana/spoTracker'
license=('LicenseRef-Upstream')
depends=('python' 'playerctl' 'tk' 'python-pillow' 'python-psutil' 'python-websocket-client' 'python-cryptography' 'python-qrcode' 'python-zeroconf')
makedepends=('git')
checkdepends=('python-pytest')
source=("spotracker::git+https://github.com/matchalattewithbanana/spoTracker.git#${SPOTRACKER_SOURCE_REF:-branch=main}")
sha256sums=('SKIP')
pkgver() {
  cd "$srcdir/spotracker"
  printf '0.1.r%s.%s' "$(git rev-list --count HEAD)" "$(git rev-parse --short HEAD)"
}
check() {
  cd "$srcdir/spotracker"
  python -m pytest -q tests/test_spotify_import.py tests/test_tracker.py tests/test_linux_tempo.py tests/test_linux_service.py
}
package() {
  cd "$srcdir/spotracker"
  install -dm755 "$pkgdir/usr/lib/spotracker" "$pkgdir/usr/bin"
  install -m644 *.py "$pkgdir/usr/lib/spotracker/"
  sed -i "s/^VERSION = .*/VERSION = \"$pkgver\"/" "$pkgdir/usr/lib/spotracker/version.py"
  cp -r templates assets "$pkgdir/usr/lib/spotracker/"
  install -Dm755 packaging/spotracker "$pkgdir/usr/bin/spotracker"
  install -Dm644 packaging/spotracker.service "$pkgdir/usr/lib/systemd/user/spotracker.service"
  install -Dm644 packaging/spotracker.desktop "$pkgdir/usr/share/applications/spotracker.desktop"
}
