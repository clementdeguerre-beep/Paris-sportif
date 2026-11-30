"""Ligne de commande : `patrimoine dashboard | demo | import | export | info | verrou`."""
from __future__ import annotations

import argparse
import json
import sys
import threading
import webbrowser
from datetime import date
from pathlib import Path

from patrimoine import config, db, store


def cmd_dashboard(args: argparse.Namespace) -> None:
    import uvicorn
    url = f"http://localhost:{args.port}"
    print(f"Patrimoine : {url}  (données : {config.data_dir()})")
    if not args.no_browser:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    # pas de journal des requêtes (aucune adresse ni recherche dans les journaux), pas de bannière « uvicorn »,
    # en-têtes X-Forwarded-* ignorés (aucun mandataire devant l'application)
    uvicorn.run("patrimoine.web.api:app", host=config.HOST, port=args.port, log_level="warning", access_log=False,
                server_header=False, proxy_headers=False)


def cmd_demo(_: argparse.Namespace) -> None:
    from patrimoine.demo import load_demo
    con = db.connect()
    if con.execute("SELECT COUNT(*) FROM transactions WHERE import_id IN "
                   "(SELECT id FROM imports WHERE format != 'Données de démonstration')").fetchone()[0]:
        sys.exit("Des relevés importés existent déjà : la démo les effacerait. "
                 "Exporte une sauvegarde puis utilise « Tout effacer » dans Réglages si tu veux vraiment la démo.")
    stats = load_demo(con)
    print(f"Démo chargée : {stats['transactions']} opérations sur {stats['accounts']} comptes.")


def cmd_import(args: argparse.Namespace) -> None:
    from patrimoine.importers import csvbank
    con = db.connect()
    path = Path(args.fichier)
    res = csvbank.parse(path.read_bytes())
    if res.warnings:
        sys.exit("\n".join(res.warnings))
    accounts = store.list_accounts(con)
    match = [a for a in accounts if str(a["id"]) == args.compte or a["name"].lower() == args.compte.lower()]
    if match:
        account_id = match[0]["id"]
    else:
        account_id = store.create_account(con, args.compte, res.institution, args.type, None)
        print(f"Compte créé : {args.compte}")
    balance = store.cents(float(args.solde.replace(",", ".").replace(" ", ""))) if args.solde else res.balance_cents
    stats = store.import_rows(con, account_id, res.rows, filename=path.name, fmt=res.format, balance_cents=balance,
                              balance_on=date.today() if args.solde else None)
    print(f"{res.format} : {stats['added']} opérations ajoutées, {stats['duplicates']} déjà présentes "
          f"({stats.get('date_min')} → {stats.get('date_max')}).")


def cmd_export(args: argparse.Namespace) -> None:
    con = db.connect()
    out = Path(args.fichier or f"patrimoine-sauvegarde-{date.today().isoformat()}.json")
    out.write_text(json.dumps(store.export_all(con), ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"Sauvegarde écrite : {out.resolve()}")


def cmd_info(_: argparse.Namespace) -> None:
    con = db.connect()
    n_tx = con.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
    n_acc = con.execute("SELECT COUNT(*) FROM accounts").fetchone()[0]
    print(f"Données : {config.db_path()}\nComptes : {n_acc}\nOpérations : {n_tx}")


def cmd_verrou(args: argparse.Namespace) -> None:
    from patrimoine import verrou
    con = db.connect()
    st = verrou.status(con)
    if args.action == "etat":
        if not st["configured"]:
            print("Aucun code PIN : l'interface en demandera un à la prochaine ouverture.")
            return
        pin = st["pin"]
        etat = ("bloqué (code de secours ou biométrie nécessaire)" if pin["disabled"]
                else f"en attente {pin['wait']} s" if pin["wait"] else "actif")
        print(f"Code PIN : {etat} · échecs d'affilée : {pin['failures']} · biométrie : {st['passkeys']} clé(s) "
              f"· verrouillage après {st['idle_minutes']} min sans activité")
        return
    if not args.oui:
        print("Cela efface le code PIN, le code de secours et la biométrie de Patrimoine (les données restent).")
        if input("Tape OUI pour confirmer : ").strip() != "OUI":
            sys.exit("Rien n'a été modifié.")
    verrou.reset(con)
    print("Verrou réinitialisé : ouvre Patrimoine et choisis un nouveau code PIN.")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="patrimoine", description="Tableau de bord de finances personnelles")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("dashboard", help="lance l'application (http://localhost:8502)")
    p.add_argument("--port", type=int, default=config.PORT)
    p.add_argument("--no-browser", action="store_true", help="ne pas ouvrir le navigateur")
    p.set_defaults(func=cmd_dashboard)
    p = sub.add_parser("demo", help="charge des données de démonstration")
    p.set_defaults(func=cmd_demo)
    p = sub.add_parser("import", help="importe un relevé CSV")
    p.add_argument("fichier")
    p.add_argument("--compte", required=True, help="nom ou numéro du compte (créé s'il n'existe pas)")
    p.add_argument("--type", default="courant", choices=list(store.ACCOUNT_TYPES))
    p.add_argument("--solde", help="solde actuel du compte, si le fichier ne le donne pas")
    p.set_defaults(func=cmd_import)
    p = sub.add_parser("export", help="écrit une sauvegarde JSON")
    p.add_argument("fichier", nargs="?")
    p.set_defaults(func=cmd_export)
    p = sub.add_parser("info", help="où sont les données")
    p.set_defaults(func=cmd_info)
    p = sub.add_parser("verrou", help="code PIN de l'interface : état, ou réinitialisation si le code est oublié")
    p.add_argument("action", choices=["etat", "reinitialiser"])
    p.add_argument("--oui", action="store_true", help="ne pas demander de confirmation")
    p.set_defaults(func=cmd_verrou)
    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
