set minimum-version := "1.55.0"
set shell := ["/bin/sh", "-cu"]

mod source 'just/source.just'
mod mvi 'just/mvi.just'

default:
    @just --list
