# Visavis

Contrôle d'écran **de PC à PC**. Deux ordinateurs, une connexion directe : pas de compte, pas de relais.

Sur le PC qui partage, Visavis affiche un code. Rien ne part tant que vous n'avez pas accepté la demande. L'autre PC saisit l'adresse et le code, puis voit l'écran. La souris et le clavier suivent si vous les avez autorisés.

## Lancer

Python 3.11 ou plus récent.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m visavis
```

Sous Windows : `py -3 -m venv .venv`, puis `.venv\Scripts\activate`.

L'interface s'ouvre sur cette machine, à l'adresse `http://127.0.0.1:47291`. Elle n'est pas accessible depuis le réseau. Le partage d'écran, lui, n'écoute que lorsque vous le démarrez (port `47520` par défaut).

## Relier deux PC

1. Installez Visavis sur les deux ordinateurs et lancez-le.
2. Sur le PC à contrôler : **Partager ce PC**, puis **Commencer le partage**. Notez le code et une adresse du type `192.168.1.20:47520`.
3. Sur l'autre PC : **Contrôler un PC**. Saisissez cette adresse, le port et le code.
4. Revenez sur le premier PC et acceptez la demande. L'adresse affichée est celle de la connexion réelle : fiez-vous à elle.
5. **Couper** d'un côté ou de l'autre rend la main. Fermer la fenêtre coupe aussi la session, au bout de quelques secondes.

Le PC qui partage doit accepter les connexions entrantes sur le port choisi (pare-feu Windows, ou le réseau local). Les deux machines doivent se joindre : même réseau, VPN, ou redirection du port sur la box.

## Ce que la session permet

- L'écran principal, en JPEG, avec trois débits : Fluide, Net, Fin.
- La souris, le défilement et le clavier, ou l'écran seul si vous décochez la prise de contrôle.
- Une seule personne à la fois. Une mauvaise demande est refusée sans vous déranger. Sans réponse, la demande expire.

Le pilotage vers **cet ordinateur** (127.0.0.1) est coupé par défaut, pour éviter qu'une souris ne se contrôle elle-même.

## Sécurité

- Le partage n'existe que tant que Visavis est ouvert et que vous l'avez lancé. Rien ne s'installe au démarrage, rien ne tourne en fond.
- Le code ne suffit pas : il faut aussi cliquer sur **Accepter**.
- L'interface locale refuse les autres sites (pas d'iframe, en-tête exigé).
- Le flux n'est **pas chiffré**. Sur un réseau dont vous n'êtes pas sûr, quelqu'un peut voir l'écran et ce qui est tapé pendant la session. Utilisez un réseau auquel vous faites confiance.

## Limites

- Écran principal seulement.
- Pas de transfert de fichiers, pas de presse-papiers.
- Sous Wayland, la capture ou le clavier peuvent être bloqués. Une session X11 est le chemin qui fonctionne.
- Sur macOS, l'enregistrement de l'écran et l'accessibilité doivent être autorisés pour Visavis.

Si `pip` échoue en compilant `evdev` sous Linux, installez les en-têtes Python (`python3-dev`) puis relancez l'installation.

## Tests

```bash
python -m unittest discover -s tests -v
```

Le test de capture a besoin d'un écran (`DISPLAY` ou `WAYLAND_DISPLAY`).
